"""Read-only Kitsu client. It only ever logs in and sends GET requests."""
import base64
import ctypes
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENV_FILE = Path(__file__).parent / ".env"


class KitsuError(Exception):
    pass


def load_config(env_file=ENV_FILE):
    values = {}
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("\"'")
    keys = ("KITSU_URL", "KITSU_TOKEN", "KITSU_EMAIL", "KITSU_PASSWORD")
    return {k: os.environ.get(k) or values.get(k, "") for k in keys}


def is_configured(config):
    has_login = config["KITSU_EMAIL"] and config["KITSU_PASSWORD"]
    return bool(config["KITSU_URL"] and (config["KITSU_TOKEN"] or has_login))


def _windows_crypt(function, raw):
    """Encrypt or decrypt with the key of the signed-in Windows user (DPAPI)."""
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_char))]

    source = Blob(len(raw), ctypes.cast(ctypes.create_string_buffer(raw, len(raw)),
                                        ctypes.POINTER(ctypes.c_char)))
    result = Blob()
    call = getattr(ctypes.WinDLL("crypt32"), function)
    if not call(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise KitsuError("Windows could not read or save the login")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(result.data, ctypes.c_void_p))


def save_login(file, config):
    if os.name != "nt":
        raise KitsuError("Remembering the login works only on Windows")
    secret = _windows_crypt("CryptProtectData", config["KITSU_PASSWORD"].encode())
    file.write_text(json.dumps({"url": config["KITSU_URL"], "email": config["KITSU_EMAIL"],
                                "password": base64.b64encode(secret).decode()}), encoding="utf-8")


def read_login(file):
    """The remembered login, or None if there is none this Windows user can read."""
    try:
        saved = json.loads(file.read_text(encoding="utf-8"))
        secret = _windows_crypt("CryptUnprotectData", base64.b64decode(saved["password"]))
        return {"KITSU_URL": saved["url"], "KITSU_TOKEN": "",
                "KITSU_EMAIL": saved["email"], "KITSU_PASSWORD": secret.decode()}
    except (OSError, ValueError, KeyError, AttributeError, KitsuError):
        return None


class Kitsu:
    def __init__(self, config):
        if not is_configured(config):
            raise KitsuError("Log in to Kitsu first")
        base = config["KITSU_URL"].rstrip("/")
        self.base = base if base.endswith("/api") else base + "/api"
        self.token = config["KITSU_TOKEN"]
        self.role = None
        if not self.token:
            answer = self._request("/auth/login", {
                "email": config["KITSU_EMAIL"], "password": config["KITSU_PASSWORD"]})
            self.token = answer.get("access_token")
            self.role = (answer.get("user") or {}).get("role")
            if not self.token:
                raise KitsuError("Kitsu refused the login")

    def _request(self, path, body=None):
        headers = {"Accept": "application/json", "User-Agent": "credit-manager"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if path == "/auth/login" and error.code in (400, 401, 403):
                raise KitsuError("Kitsu did not accept this email and password") from None
            if error.code in (401, 422):
                raise KitsuError("Kitsu no longer accepts this login") from None
            if error.code == 403:
                raise KitsuError(f"This Kitsu account may not read {path.split('?')[0]}") from None
            raise KitsuError(f"Kitsu answered {error.code} on {path.split('?')[0]}") from None
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            raise KitsuError(f"Could not read from Kitsu: {error}") from None

    def projects(self):
        return [{"id": p["id"], "name": p["name"]} for p in self._request("/data/projects/open")]

    def tasks(self, project_ids):
        """Every asset task of the given projects, flattened to what credits need."""
        departments = {d["id"]: d["name"] for d in self._request("/data/departments")}
        types = {t["id"]: (t["name"], departments.get(t.get("department_id"), ""))
                 for t in self._request("/data/task-types")}
        people = {}
        for p in self._request("/data/persons"):
            name = p.get("full_name") or f"{p.get('first_name', '')} {p.get('last_name', '')}"
            people[p["id"]] = " ".join(name.split())
        result = {}
        for project_id in project_ids:
            query = urllib.parse.urlencode({"project_id": project_id})
            assets = {a["id"]: a["name"] for a in self._request("/data/assets?" + query)
                      if not a.get("canceled")}
            for t in self._request(f"/data/tasks?{query}&relations=true"):
                if t.get("entity_id") not in assets or t.get("task_type_id") not in types:
                    continue
                result[t["id"]] = {
                    "project": project_id,
                    "asset": assets[t["entity_id"]],
                    "type": types[t["task_type_id"]][0],
                    "department": types[t["task_type_id"]][1],
                    "created": (t.get("created_at") or "")[:10],
                    "start": (t.get("real_start_date") or t.get("start_date") or "")[:10],
                    "people": sorted(people[i] for i in t.get("assignees") or [] if i in people),
                }
        return result
