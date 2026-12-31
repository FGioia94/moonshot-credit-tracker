"""Read-only Kitsu client. It only ever logs in and sends GET requests."""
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


class Kitsu:
    def __init__(self, config):
        if not is_configured(config):
            raise KitsuError("Kitsu is not configured: fill in manager/.env")
        base = config["KITSU_URL"].rstrip("/")
        self.base = base if base.endswith("/api") else base + "/api"
        self.token = config["KITSU_TOKEN"]
        if not self.token:
            answer = self._request("/auth/login", {
                "email": config["KITSU_EMAIL"], "password": config["KITSU_PASSWORD"]})
            self.token = answer.get("access_token")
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
            if error.code in (401, 422):
                raise KitsuError("Kitsu rejected the credentials in manager/.env") from None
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
