"""Run:  python -m unittest discover manager"""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import core
import kitsu
import server

OLD = "2026-01-10T09:00:00"
NEW = "2026-06-10T09:00:00"


class FakeKitsu:
    """Answers the same addresses as a real Kitsu, from editable lists."""

    def __init__(self):
        self.tasks, self.requests = [], []
        self.db = {
            "/api/data/projects/open": [{"id": "p1", "name": "Shop"}],
            "/api/data/task-types": [{"id": "mod", "name": "Modeling"}, {"id": "tex", "name": "Texturing"},
                                     {"id": "idle", "name": "Idle", "department_id": "d1"},
                                     {"id": "polish", "name": "Polish", "department_id": "d1"}],
            "/api/data/departments": [{"id": "d1", "name": "Animation"}],
            "/api/data/persons": [{"id": "ann", "full_name": "Ann Bee"}, {"id": "bob", "full_name": "bob  Cee"},
                                  {"id": "eve", "full_name": "Eve Dee"}],
            "/api/data/assets": [{"id": "cat", "name": "cat"}, {"id": "lion", "name": "lion male"},
                                 {"id": "old", "name": "old", "canceled": True}],
        }
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests.append(self.path)
                path = self.path.split("?")[0]
                ok = self.headers.get("Authorization") == "Bearer test"
                body = json.dumps(fake.tasks if path == "/api/data/tasks" else fake.db[path]).encode()
                self.send_response(200 if ok else 401)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                ok = sent == {"email": "me@test", "password": "p\u00e0ss"}
                self.send_response(200 if ok else 400)
                self.end_headers()
                self.wfile.write(json.dumps({"access_token": "test", "user": {"role": "admin"}} if ok else {}).encode())

            def log_message(self, *args):
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def task(self, id, asset, type, people, created=OLD, start=None):
        self.tasks = [t for t in self.tasks if t["id"] != id] + [{
            "id": id, "entity_id": asset, "task_type_id": type, "assignees": people,
            "created_at": created, "start_date": start}]


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.fake = FakeKitsu()
        self.data = {"Cat_Model": {"Ann Bee": 1.5, "Bob Cee": 0.3}, "Lion_Male_Model": {"Zed": 2}, "Cat_Gold": {"Zed": 1.0}}
        (self.dir / "data.json").write_bytes(json.dumps(self.data, indent=4).replace("\n", "\r\n").encode())
        (self.dir / ".env").write_text(f"KITSU_URL=http://127.0.0.1:{self.fake.http.server_port}\nKITSU_TOKEN=test\n")
        self.store = server.Store(self.dir / "data.json", self.dir / "state.json", self.dir / "bk", self.dir / ".env")
        self.op(op="settings", projects=["p1"])

    def tearDown(self):
        self.fake.http.shutdown()
        self.fake.http.server_close()
        self.temp.cleanup()

    def op(self, **op):
        return self.store.change(lambda d, s: core.apply_op(d, s, op))

    def json(self):
        return json.loads((self.dir / "data.json").read_text(encoding="utf-8"))

    def rule(self, **extra):
        self.op(op="saveRule", rule={"person": "Gil", "department": "Textures", "credit": 0.2, "from": "2026-06-01", **extra})

    def test_sync_adds_zero_credits_and_keeps_existing_ones(self):
        self.fake.task("1", "cat", "mod", ["ann", "bob", "eve"])
        self.fake.task("2", "cat", "tex", ["bob"])
        self.fake.task("3", "lion", "tex", [])
        self.fake.task("4", "old", "tex", ["ann"])
        self.store.sync()
        self.assertEqual(self.json(), {
            "Cat_Model": {"Ann Bee": 1.5, "Bob Cee": 0.3, "Eve Dee": 0.0},
            "Lion_Male_Model": {"Zed": 2}, "Cat_Gold": {"Zed": 1.0},
            "Cat_Textures": {"Bob Cee": 0.0}, "Lion_Male_Textures": {}})
        self.assertEqual(self.store.sync(), [])
        self.assertIn(b"\r\n", (self.dir / "data.json").read_bytes())

    def test_task_types_of_one_department_share_an_entry(self):
        self.fake.task("1", "cat", "idle", ["ann"], OLD)
        self.fake.task("2", "cat", "polish", ["bob"], NEW)
        self.store.sync()
        self.rule(department="Animation")
        self.assertEqual(self.json()["Cat_Animation"], {"Ann Bee": 0.0, "Bob Cee": 0.0, "Gil": 0.2})
        self.assertEqual(core.default_suffix("Lookdev", "Surfacing"), "Lookdev")
        self.assertEqual(core.default_suffix("Muscle UV", "Modeling"), "Model")
        self.assertEqual(core.default_suffix("Fur Lookdev", "Grooming"), "Groom")
        self.assertEqual(core.default_suffix("Surfacing", "Surfacing"), "Surfacing")

    @unittest.skipUnless(os.name == "nt", "the login is remembered with Windows encryption")
    def test_login_is_remembered_encrypted_until_logout(self):
        (self.dir / ".env").unlink()
        url = f"http://127.0.0.1:{self.fake.http.server_port}"
        self.assertFalse(self.store.view()["configured"])
        with self.assertRaises(kitsu.KitsuError):
            self.store.login({"url": url, "email": "me@test", "password": "no", "remember": True})
        self.assertFalse((self.dir / "login.json").exists())
        body = {"url": url, "email": "me@test", "password": "p\u00e0ss", "remember": True}
        self.assertEqual(self.store.login(body), {"role": "admin"})
        self.assertNotIn("p\u00e0ss", (self.dir / "login.json").read_text(encoding="utf-8"))
        self.assertNotIn("p\u00e0ss", json.dumps(self.store.view(), ensure_ascii=False))
        self.fake.task("1", "cat", "tex", ["ann"])
        restarted = server.Store(self.dir / "data.json", self.dir / "state.json", self.dir / "bk", self.dir / ".env")
        restarted.sync()
        self.assertIn("Cat_Textures", self.json())
        restarted.logout()
        self.assertFalse(restarted.view()["configured"])

    def test_pipeline_department_is_skipped_until_switched_on(self):
        self.fake.db["/api/data/departments"].append({"id": "d2", "name": "Pipeline"})
        self.fake.db["/api/data/task-types"].append({"id": "pipe", "name": "Pipeline", "department_id": "d2"})
        self.fake.task("1", "cat", "pipe", ["eve"])
        self.assertEqual(self.store.sync(), [])
        self.op(op="saveDepartment", type="Pipeline", suffix="Pipeline", enabled=True)
        self.assertEqual(self.json()["Cat_Pipeline"], {"Eve Dee": 0.0})

    def test_dry_run_writes_nothing(self):
        self.fake.task("1", "cat", "tex", ["ann"])
        self.assertEqual(len(self.store.sync(dry=True)), 1)
        self.assertEqual(self.json(), self.data)
        self.assertFalse((self.dir / "bk").exists())

    def test_first_write_backs_up_the_original(self):
        self.fake.task("1", "cat", "tex", ["ann"])
        self.store.sync()
        saved = next((self.dir / "bk").glob("*/data.json"))
        self.assertEqual(json.loads(saved.read_text()), self.data)

    def test_new_assignment_and_unassignment(self):
        self.fake.task("1", "cat", "tex", ["ann", "bob"])
        self.store.sync()
        self.op(op="setCredit", entry="Cat_Textures", person="Ann Bee", value=2)
        self.fake.task("1", "cat", "tex", ["eve"])
        self.store.sync()
        self.assertEqual(self.json()["Cat_Textures"], {"Ann Bee": 2.0, "Eve Dee": 0.0})

    def test_global_credit_applies_from_date_and_to_future_tasks(self):
        self.fake.task("1", "cat", "tex", ["ann"], OLD)
        self.store.sync()
        self.rule()
        self.assertEqual(self.json()["Cat_Textures"], {"Ann Bee": 0.0})
        self.fake.task("2", "lion", "tex", ["ann"], NEW)
        self.store.sync()
        self.assertEqual(self.json()["Lion_Male_Textures"], {"Ann Bee": 0.0, "Gil": 0.2})

    def test_global_credit_by_start_date_and_end(self):
        self.fake.task("1", "cat", "tex", [], OLD, start="2026-07-01T00:00:00")
        self.store.sync()
        self.rule(basis="start")
        self.assertEqual(self.json()["Cat_Textures"], {"Gil": 0.2})
        rule = self.store.view()["rules"][0]
        self.op(op="saveRule", rule={**rule, "to": "2026-06-30"})
        self.assertEqual(self.json()["Cat_Textures"], {})

    def test_global_credit_changes_and_deletion_spare_manual_values(self):
        self.fake.task("1", "cat", "tex", ["ann"], NEW)
        self.fake.task("2", "lion", "tex", [], NEW)
        self.fake.task("3", "cat", "mod", [], NEW)
        self.store.sync()
        self.rule()
        self.rule(person="Ann Bee")
        self.rule(person="Ann Bee", department="Model")
        self.assertEqual(self.json()["Cat_Model"]["Ann Bee"], 1.5)
        self.op(op="setCredit", entry="Cat_Textures", person="Gil", value=0.9)
        for rule in self.store.view()["rules"]:
            self.op(op="deleteRule", id=rule["id"])
        self.assertEqual(self.json()["Cat_Textures"], {"Ann Bee": 0.0, "Gil": 0.9})
        self.assertEqual(self.json()["Lion_Male_Textures"], {})
        self.assertEqual(self.json()["Cat_Model"]["Ann Bee"], 1.5)

    def test_edits_made_directly_in_the_file_win(self):
        self.fake.task("1", "cat", "tex", ["ann", "bob"], NEW)
        self.store.sync()
        self.rule()
        data = self.json()
        data["Cat_Textures"] = {"Ann Bee": 0.7, "Gil": 0.0}
        (self.dir / "data.json").write_text(json.dumps(data))
        self.store.sync()
        self.assertEqual(self.json()["Cat_Textures"], {"Ann Bee": 0.7, "Gil": 0.0})

    def test_removed_people_and_entries_stay_removed(self):
        self.fake.task("1", "cat", "tex", ["ann", "bob"])
        self.fake.task("2", "lion", "tex", ["ann"])
        self.store.sync()
        self.op(op="removePerson", entry="Cat_Textures", person="Ann Bee")
        self.op(op="deleteEntry", entry="Lion_Male_Textures")
        self.store.sync()
        self.assertEqual(self.json()["Cat_Textures"], {"Bob Cee": 0.0})
        self.assertNotIn("Lion_Male_Textures", self.json())
        self.op(op="resetPerson", entry="Cat_Textures", person="Ann Bee")
        self.op(op="restoreEntry", entry="Lion_Male_Textures")
        self.assertIn("Ann Bee", self.json()["Cat_Textures"])
        self.assertEqual(self.json()["Lion_Male_Textures"], {"Ann Bee": 0.0})

    def test_aliases_and_renamed_departments_leave_no_leftovers(self):
        self.fake.task("1", "cat", "tex", ["eve"], NEW)
        self.store.sync()
        self.rule()
        self.op(op="setAlias", table="people", name="Eve Dee", target="Eva D")
        self.op(op="saveDepartment", type="Texturing", suffix="Surfacing", enabled=True)
        self.assertNotIn("Cat_Textures", self.json())
        self.assertEqual(self.json()["Cat_Surfacing"], {"Eva D": 0.0, "Gil": 0.2})
        self.op(op="saveDepartment", type="Texturing", suffix="Surfacing", enabled=False)
        self.assertEqual(self.json(), self.data)

    def test_deleted_task_keeps_filled_credits_only(self):
        self.fake.task("1", "cat", "tex", ["ann"])
        self.fake.task("2", "lion", "tex", ["ann"])
        self.store.sync()
        self.op(op="setCredit", entry="Cat_Textures", person="Ann Bee", value=1)
        self.fake.tasks = []
        self.store.sync()
        self.assertEqual(self.json()["Cat_Textures"], {"Ann Bee": 1.0})
        self.assertNotIn("Lion_Male_Textures", self.json())

    def test_bad_input_and_bad_token_change_nothing(self):
        for value in (-1, float("nan"), None, "2", True):
            with self.assertRaises(core.CreditError):
                self.op(op="setCredit", entry="Cat_Model", person="Ann Bee", value=value)
        (self.dir / ".env").write_text(f"KITSU_URL=http://127.0.0.1:{self.fake.http.server_port}\nKITSU_TOKEN=wrong\n")
        with self.assertRaises(kitsu.KitsuError):
            self.store.sync()
        self.assertEqual(self.json(), self.data)


if __name__ == "__main__":
    unittest.main()
