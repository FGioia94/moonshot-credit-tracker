"""Rules that turn Kitsu tasks into credit entries.

`data` is assets_data.json exactly as the report reads it:
    {"Cat_Model": {"Artist": 1.5}}
`state` is everything the report must not see: Kitsu tasks, global credits, and
which values the manager wrote itself. A value written by a person always wins.
"""
import copy
import math
import re
import unicodedata
import uuid
from collections import Counter

# How a word in a Kitsu task type or department (at the start of a word) is named in the JSON.
KNOWN_SUFFIXES = [("model", "Model"), ("sculpt", "Model"), ("retopo", "Model"),
                  ("textur", "Textures"), ("lookdev", "Lookdev"), ("look dev", "Lookdev"),
                  ("rig", "Rig"), ("skinning", "Rig"), ("anim", "Animation"),
                  ("cfx", "CFX"), ("muscle", "CFX"), ("sim", "CFX"),
                  ("groom", "Groom"), ("hair", "Groom"), ("fur", "Groom")]

# Kitsu departments that get no entries unless switched on in the page.
SKIPPED_DEPARTMENTS = {"pipeline"}


class CreditError(Exception):
    pass


def new_state():
    return {"settings": {"projects": [], "autoSync": False, "minutes": 10},
            "departments": {}, "people": {}, "assets": {}, "rules": [],
            "tasks": {}, "entries": {}, "lastSync": None}


# ---- names -----------------------------------------------------------------

def norm(text):
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if c.isalnum()).lower()


def person_key(name):
    return " ".join(sorted(filter(None, (norm(w) for w in name.split()))))


def tidy(name):
    words = [w for w in re.split(r"[\W_]+", name) if w]
    return "_".join(w[0].upper() + w[1:] for w in words)


def default_suffix(type_name, department=""):
    """From the Kitsu department, or from the task type where the department has
    no single name in the JSON (Surfacing is split into Textures and Lookdev)."""
    for name in (department, type_name):
        words = " " + re.sub(r"[\W_]+", " ", name.lower())
        for key, suffix in KNOWN_SUFFIXES:
            if " " + key in words:
                return suffix
    return tidy(department or type_name)


class Names:
    """Maps Kitsu names to the spelling already used in the JSON."""

    def __init__(self, data, state):
        self.state = state
        self.counts = Counter(p for people in data.values() for p in people)
        self.by_key = {}
        for name, _ in self.counts.most_common():
            self.by_key.setdefault(person_key(name), name)
        self.entries = {norm(k): k for k in data}
        self.prefixes = {}
        for key in data:
            prefix = key.rsplit("_", 1)[0]
            self.prefixes.setdefault(norm(prefix), prefix)

    def person(self, kitsu_name):
        if kitsu_name in self.state["people"]:
            return self.state["people"][kitsu_name]
        if kitsu_name in self.counts:
            return kitsu_name
        return self.by_key.get(person_key(kitsu_name), kitsu_name)

    def asset(self, kitsu_name):
        alias = self.state["assets"].get(kitsu_name)
        return alias or self.prefixes.get(norm(kitsu_name)) or tidy(kitsu_name)

    def entry(self, task):
        """The JSON key for a task, or None if its department is switched off."""
        department = self.state["departments"].get(task["type"])
        if not department or not department["enabled"]:
            return None
        key = f"{self.asset(task['asset'])}_{department['suffix']}"
        return self.entries.get(norm(key), key)


# ---- reconcile -------------------------------------------------------------

def meta_for(state, key, created=False):
    return state["entries"].setdefault(
        key, {"created": created, "seeded": [], "auto": {}, "locks": {}, "hidden": False})


def applies(rule, suffix, task):
    day = task["start"] if rule["basis"] == "start" else task["created"]
    return (rule["department"] == suffix and bool(day) and day >= rule["from"]
            and (not rule["to"] or day <= rule["to"]))


def group_tasks(data, state):
    names, grouped = Names(data, state), {}
    for task in state["tasks"].values():
        key = names.entry(task)
        if key:
            grouped.setdefault(key, []).append(task)
    return names, grouped


def untouched(entry, meta):
    """True if nobody but the manager ever wrote in this entry."""
    return (meta["created"] and not meta["locks"]
            and all((p in meta["seeded"] and v == 0) or meta["auto"].get(p) == v
                    for p, v in entry.items()))


def reconcile(data, state):
    """Bring data in line with state, in place."""
    names, grouped = group_tasks(data, state)

    for key in [k for k in state["entries"] if k not in grouped]:
        meta = state["entries"][key]
        if key in data and untouched(data[key], meta):
            del data[key]
        if key not in data and not meta["hidden"]:
            del state["entries"][key]

    for key, tasks in grouped.items():
        known = key in state["entries"]
        meta = meta_for(state, key, created=key not in data)
        if key not in data:
            if meta["hidden"]:
                continue
            if known:  # deleted by hand from the file: leave it deleted
                meta.update(hidden=True, seeded=[], auto={}, locks={})
                continue
            data[key] = {}
        meta["hidden"] = False
        entry, auto, locks = data[key], meta["auto"], meta["locks"]
        seeded = set(meta["seeded"])

        # Changes made by hand in the file count as manual edits.
        for person, value in list(auto.items()):
            if entry.get(person) != value:
                locks[person] = "edited" if person in entry else "removed"
                del auto[person]
        for person in list(seeded):
            if person not in entry:
                locks.setdefault(person, "removed")
                seeded.discard(person)
            elif entry[person] != 0:
                seeded.discard(person)

        assigned = list(dict.fromkeys(names.person(p) for t in tasks for p in t["people"]))
        wanted = {}
        for rule in sorted(state["rules"], key=lambda r: r["from"]):
            suffix_tasks = [t for t in tasks
                            if applies(rule, state["departments"][t["type"]]["suffix"], t)]
            if suffix_tasks:
                wanted[rule["person"]] = rule["credit"]

        for person in assigned:
            if person not in entry and person not in locks:
                entry[person] = 0.0
                seeded.add(person)
        for person, credit in wanted.items():
            if person in locks:
                continue
            if person not in entry or person in seeded or person in auto:
                entry[person] = auto[person] = credit
                seeded.discard(person)
        for person in [p for p in auto if p not in wanted]:
            del auto[person]
            if person in assigned:
                entry[person] = 0.0
                seeded.add(person)
            else:
                del entry[person]
        for person in [p for p in seeded if p not in assigned]:
            del entry[person]
            seeded.discard(person)
        meta["seeded"] = sorted(seeded)


def merge_tasks(data, state, fetched):
    """Store the tasks just read from Kitsu."""
    for task in fetched.values():
        state["departments"].setdefault(
            task["type"], {"suffix": default_suffix(task["type"], task["department"]),
                           "enabled": norm(task["department"] or task["type"]) not in SKIPPED_DEPARTMENTS})
    _, grouped = group_tasks(data, state)
    credited = {id(t) for key, tasks in grouped.items() for t in tasks
                if any(data.get(key, {}).values())}
    # A task no longer in the chosen productions goes away only while nobody has credit for it.
    kept = {i: t for i, t in state["tasks"].items() if i not in fetched and id(t) in credited}
    state["tasks"] = {**kept, **fetched}


def diff(before, after):
    changes = []
    for key in after:
        if key not in before:
            changes.append({"kind": "new", "entry": key, "people": after[key]})
            continue
        for person, value in after[key].items():
            if before[key].get(person) != value:
                changes.append({"kind": "credit", "entry": key, "person": person,
                                "from": before[key].get(person), "to": value})
        for person in before[key]:
            if person not in after[key]:
                changes.append({"kind": "credit", "entry": key, "person": person,
                                "from": before[key][person], "to": None})
    changes += [{"kind": "removed", "entry": k} for k in before if k not in after]
    return changes


# ---- edits from the UI -----------------------------------------------------

def text(value, label):
    value = " ".join(str(value or "").split())
    if not value:
        raise CreditError(f"{label} is required")
    return value


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise CreditError("A credit must be a number, zero or more")
    return float(value)


def day(value, label, optional=False):
    if optional and not value:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value or "")):
        raise CreditError(f"{label} must be a date")
    return value


def entry_of(data, op):
    if op.get("entry") not in data:
        raise CreditError("That entry no longer exists. Reload the page")
    return data[op["entry"]]


def apply_op(data, state, op):
    kind = op.get("op")
    if kind == "setCredit":
        entry, person, value = entry_of(data, op), text(op.get("person"), "Name"), number(op.get("value"))
        meta = meta_for(state, op["entry"])
        entry[person] = value
        meta["locks"][person] = "edited"
        meta["auto"].pop(person, None)
        meta["seeded"] = [p for p in meta["seeded"] if p != person]
    elif kind == "removePerson":
        entry_of(data, op).pop(op.get("person"), None)
        meta = meta_for(state, op["entry"])
        meta["locks"][op["person"]] = "removed"
        meta["auto"].pop(op["person"], None)
        meta["seeded"] = [p for p in meta["seeded"] if p != op["person"]]
    elif kind == "resetPerson":
        entry, person = entry_of(data, op), op.get("person")
        _, grouped = group_tasks(data, state)
        if op["entry"] not in grouped:
            raise CreditError("This entry is not linked to a Kitsu task")
        meta = meta_for(state, op["entry"])
        if person in meta["locks"]:
            del meta["locks"][person]
            entry.pop(person, None)
    elif kind == "addEntry":
        key = tidy(text(op.get("entry"), "Entry name"))
        if not key or norm(key) in {norm(k) for k in data}:
            raise CreditError("An entry with that name already exists")
        data[key] = {}
        meta_for(state, key).update(hidden=False)
    elif kind == "deleteEntry":
        entry_of(data, op)
        del data[op["entry"]]
        meta_for(state, op["entry"]).update(
            created=True, hidden=True, seeded=[], auto={}, locks={})
    elif kind == "restoreEntry":
        state["entries"].pop(op.get("entry"), None)
    elif kind == "saveRule":
        given = op.get("rule") or {}
        rule = {"id": given.get("id") or uuid.uuid4().hex[:12],
                "person": text(given.get("person"), "Name"),
                "department": text(given.get("department"), "Department"),
                "credit": number(given.get("credit")),
                "from": day(given.get("from"), "Start"),
                "to": day(given.get("to"), "End", optional=True),
                "basis": "start" if given.get("basis") == "start" else "created"}
        if rule["to"] and rule["to"] < rule["from"]:
            raise CreditError("The end date is before the start date")
        state["rules"] = [r for r in state["rules"] if r["id"] != rule["id"]] + [rule]
    elif kind == "deleteRule":
        state["rules"] = [r for r in state["rules"] if r["id"] != op.get("id")]
    elif kind == "saveDepartment":
        if op.get("type") not in state["departments"]:
            raise CreditError("Unknown Kitsu task type")
        old = state["departments"][op["type"]]
        suffix = tidy(text(op.get("suffix"), "Suffix"))
        if not suffix:
            raise CreditError("Suffix is required")
        state["departments"][op["type"]] = {"suffix": suffix, "enabled": bool(op.get("enabled"))}
        # Global credits follow a rename, unless another task type still uses the old name.
        if old["suffix"] not in {d["suffix"] for d in state["departments"].values()}:
            for rule in state["rules"]:
                if rule["department"] == old["suffix"]:
                    rule["department"] = suffix
    elif kind == "setAlias":
        table = state["people" if op.get("table") == "people" else "assets"]
        source, target = text(op.get("name"), "Name"), " ".join(str(op.get("target") or "").split())
        if target:
            table[source] = target if op.get("table") == "people" else tidy(target)
        else:
            table.pop(source, None)
    elif kind == "settings":
        minutes = op.get("minutes", state["settings"]["minutes"])
        if not isinstance(minutes, int) or not 1 <= minutes <= 1440:
            raise CreditError("Minutes must be between 1 and 1440")
        state["settings"] = {"projects": [str(p) for p in op.get("projects", state["settings"]["projects"])],
                             "autoSync": bool(op.get("autoSync", state["settings"]["autoSync"])),
                             "minutes": minutes}
    else:
        raise CreditError("Unknown action")


def run(data, state, change):
    """Apply `change` to copies and reconcile. Returns (data, state, changes)."""
    new_data, new_state_ = copy.deepcopy(data), copy.deepcopy(state)
    reconcile(new_data, new_state_)  # first absorb edits made by hand in the file
    change(new_data, new_state_)
    reconcile(new_data, new_state_)
    return new_data, new_state_, diff(data, new_data)
