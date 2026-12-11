"""EVCO quote run scheduler.

Reads a small settings file on the EVCO server and creates, updates or deletes the nightly
quote-run schedule in watsonx Orchestrate through IBM's scheduling API.

Orchestrate itself starts the run at START_TIME. This script only keeps the Orchestrate
schedule in line with the settings file, so it can run at any time (for example every hour
from Windows Task Scheduler). If nothing changed, it changes nothing.

Usage:
  python evco_scheduler.py --settings dev.cfg --check      test the key, the workflow and the agent, change nothing
  python evco_scheduler.py --settings dev.cfg --dry-run    show what would be sent, change nothing
  python evco_scheduler.py --settings dev.cfg              apply the settings (create, update or delete the schedule)
  python evco_scheduler.py --settings dev.cfg --show       show the saved schedule and its recent runs

Needs Python 3.9 or newer and the tzdata package (pip install tzdata). Nothing else.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

IAM_URL = "https://iam.cloud.ibm.com/identity/token"
PLANT_TZ = "America/Chicago"      # the workflow's cut-off check works in US Central time
RENEW_WHEN_DAYS_LEFT = 7          # extend the schedule's end date when fewer days than this remain
REQUIRED = ["STATUS", "START_TIME", "STOP_TIME", "TIMEZONE", "ORCHESTRATE_URL",
            "WORKFLOW_NAME", "AGENT_NAME", "SCHEDULE_NAME", "API_KEY_NAME"]


# ---------------------------------------------------------------- logging

LOG_FILE = None


def log(msg):
    line = f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    line = re.sub(r"eyJ[\w\-.]{20,}", "<token>", line)
    print(line)
    if LOG_FILE:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def fail(msg):
    log("ERROR " + msg)
    sys.exit(1)


# ---------------------------------------------------------------- settings

def read_kv(path):
    out = {}
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip().upper()] = v
    return out


def read_settings(path):
    if not os.path.exists(path):
        fail(f"settings file not found: {path}")
    s = read_kv(path)
    missing = [k for k in REQUIRED if not s.get(k)]
    if missing:
        fail(f"settings file is missing: {', '.join(missing)}")
    s["STATUS"] = s["STATUS"].upper()
    if s["STATUS"] not in ("ON", "OFF"):
        fail(f"STATUS must be ON or OFF, got {s['STATUS']}")
    for k in ("START_TIME", "STOP_TIME"):
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", s[k]):
            fail(f"{k} must be HH:MM on the 24-hour clock (for example 21:00), got {s[k]}")
    if s["START_TIME"] == s["STOP_TIME"]:
        fail("START_TIME and STOP_TIME must be different")
    try:
        ZoneInfo(s["TIMEZONE"])
    except Exception:
        fail(f"TIMEZONE {s['TIMEZONE']} is not a valid name, use for example America/Chicago")
    s["ORCHESTRATE_URL"] = s["ORCHESTRATE_URL"].rstrip("/")
    s["DAYS_AHEAD"] = int(s.get("DAYS_AHEAD") or 30)
    if s["DAYS_AHEAD"] < 8:
        fail("DAYS_AHEAD must be 8 or more")
    return s


def read_api_key(s):
    """The key comes from a Windows environment variable, or from the secrets file, under API_KEY_NAME."""
    name = s["API_KEY_NAME"]
    key = os.environ.get(name, "").strip()
    if not key and s.get("SECRETS_FILE"):
        if not os.path.exists(s["SECRETS_FILE"]):
            fail(f"SECRETS_FILE not found: {s['SECRETS_FILE']}")
        key = read_kv(s["SECRETS_FILE"]).get(name.upper(), "").strip()
    if not key:
        fail(f"no API key found: set {name} in SECRETS_FILE or as an environment variable")
    return key


# ---------------------------------------------------------------- HTTP

def http(method, url, headers=None, body=None, form=None, timeout=90):
    data = None
    h = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def get_token(api_key):
    last = ""
    for attempt in range(3):
        try:
            code, _, text = http("POST", IAM_URL, headers={"Accept": "application/json"},
                                 form={"grant_type": "urn:ibm:params:oauth:grant-type:apikey", "apikey": api_key})
            if code == 200:
                return json.loads(text)["access_token"]
            last = f"HTTP {code} {text[:200]}"
            if code in (400, 401):
                break
        except Exception as e:
            last = str(e)[:200]
        time.sleep(5)
    fail(f"could not get an IBM token from the API key ({last}). Check the key and that this server can reach iam.cloud.ibm.com")


class Orchestrate:
    def __init__(self, base, token):
        self.base = base
        self.token = token
        self.mcp_url = base + "/v1/orchestrate/flows/mcp"
        self.session = None
        self.n = 0

    def get(self, path):
        code, _, text = http("GET", self.base + "/v1/orchestrate" + path,
                             headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"})
        if code != 200:
            fail(f"GET {path} returned HTTP {code}: {text[:300]}")
        return json.loads(text)

    def rpc(self, method, params=None, notify=False):
        self.n += 1
        body = {"jsonrpc": "2.0", "method": method}
        if not notify:
            body["id"] = self.n
        if params is not None:
            body["params"] = params
        h = {"Authorization": "Bearer " + self.token, "Accept": "application/json, text/event-stream"}
        if self.session:
            h["mcp-session-id"] = self.session
        code, headers, text = http("POST", self.mcp_url, headers=h, body=body)
        sid = {k.lower(): v for k, v in headers.items()}.get("mcp-session-id")
        if sid:
            self.session = sid
        if notify:
            return None
        if "data:" in text[:400]:
            text = "\n".join(l[5:].strip() for l in text.splitlines() if l.startswith("data:"))
        if code != 200:
            fail(f"scheduling API ({method}) returned HTTP {code}: {text[:300]}")
        try:
            return json.loads(text)
        except Exception:
            fail(f"scheduling API ({method}) returned something unexpected: {text[:300]}")

    def start(self):
        self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                "clientInfo": {"name": "evco-scheduler", "version": "1.0"}})
        self.rpc("notifications/initialized", notify=True)

    def call(self, tool, args):
        """Returns (ok, text) from one scheduling tool."""
        r = self.rpc("tools/call", {"name": tool, "arguments": args})
        res = r.get("result") or {}
        try:
            text = res["content"][0]["text"]
        except Exception:
            text = json.dumps(r)[:800]
        ok = "error" not in r and not res.get("isError")
        return ok, text


# ---------------------------------------------------------------- schedule logic

def find_one(items, display, what):
    hits = [x for x in items if display in (x.get("display_name"), x.get("name"))]
    if len(hits) != 1:
        names = ", ".join(sorted({(x.get("display_name") or x.get("name") or "?") for x in items
                                  if display.lower()[:12] in (x.get("display_name") or x.get("name") or "").lower()}))
        fail(f"{what} '{display}': found {len(hits)} matches. Similar names: {names or 'none'}")
    return hits[0]


def lookup(o, s):
    flow = find_one(o.get("/tools"), s["WORKFLOW_NAME"], "workflow")
    agent = find_one(o.get("/agents"), s["AGENT_NAME"], "agent")
    live = [e for e in agent.get("environments") or [] if e.get("name") == "live"]
    if not live or not live[0].get("current_version"):
        fail(f"agent '{s['AGENT_NAME']}' has no live (deployed) version. Deploy it first")
    tools = set(agent.get("tools") or [])
    if tools and flow.get("id") not in tools and flow.get("name") not in tools:
        log(f"WARNING the workflow does not look attached to agent '{s['AGENT_NAME']}'. Attach it if the schedule fails")
    return flow, agent, live[0]


def next_start(s):
    tz = ZoneInfo(s["TIMEZONE"])
    now = dt.datetime.now(tz)
    h, m = map(int, s["START_TIME"].split(":"))
    st = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return st if st > now else st + dt.timedelta(days=1)


def cutoff_central(s, start):
    """STOP_TIME on the night after the start, converted to Central time for the workflow."""
    h, m = map(int, s["STOP_TIME"].split(":"))
    e = start.replace(hour=h, minute=m)
    if e <= start:
        e += dt.timedelta(days=1)
    e = e.astimezone(ZoneInfo(PLANT_TZ))
    return e.hour, e.minute


def build(s, flow, agent, live):
    start = next_start(s)
    ch, cm = cutoff_central(s, start)
    end_date = (dt.datetime.now(ZoneInfo(s["TIMEZONE"])).date() + dt.timedelta(days=s["DAYS_AHEAD"])).isoformat()
    data = {"kind": "flow_run", "flow_id": flow["id"], "environment_id": "live",
            "agent_id": agent["id"], "caller_agent_id": agent["id"], "environment_uid": live["id"],
            "flow_input": {"cutoff_hour": ch, "cutoff_minute": cm},
            "prompt": f"Scheduled quote run, stop {s['STOP_TIME']} {s['TIMEZONE']}"}
    options = {"repeat_opts": {"schedule_config": {
        "frequency": "daily", "interval": 1, "time": start.strftime("%I:%M %p"),
        "start_date": start.strftime("%Y-%m-%d"), "end_date": end_date, "timezone": s["TIMEZONE"]}}}
    sig = hashlib.sha256(json.dumps([s["START_TIME"], s["STOP_TIME"], s["TIMEZONE"], s["SCHEDULE_NAME"],
                                     flow["id"], agent["id"], live["id"]]).encode()).hexdigest()[:16]
    return start, (ch, cm), end_date, data, options, sig


def load_state(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(path, st):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)


def schedule_info(o, sid):
    ok, text = o.call("get_schedule", {"schedule_id": sid})
    if not ok:
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


def is_active(info):
    return bool(info) and str(info.get("state", "")).lower() not in ("completed", "deleted", "cancelled", "canceled", "failed", "expired")


# ---------------------------------------------------------------- main

def main():
    global LOG_FILE
    ap = argparse.ArgumentParser(description="Keep the Orchestrate quote-run schedule in line with the settings file.")
    ap.add_argument("--settings", required=True, help="path to the settings file, for example dev.cfg")
    ap.add_argument("--check", action="store_true", help="test the key, workflow and agent, change nothing")
    ap.add_argument("--dry-run", action="store_true", help="show what would be sent, change nothing")
    ap.add_argument("--show", action="store_true", help="show the saved schedule and its recent runs")
    a = ap.parse_args()

    spath = os.path.abspath(a.settings)
    stem = os.path.splitext(spath)[0]
    LOG_FILE = stem + ".log"
    state_path = stem + ".state.json"
    s = read_settings(spath)
    st = load_state(state_path)

    o = Orchestrate(s["ORCHESTRATE_URL"], get_token(read_api_key(s)))
    o.start()

    if a.show:
        sid = st.get("schedule_id")
        if not sid:
            fail("no schedule created yet by this script")
        print(o.call("get_schedule", {"schedule_id": sid})[1])
        print(o.call("get_schedule_logs", {"schedule_id": sid})[1])
        return

    flow, agent, live = lookup(o, s)
    if a.check:
        log(f"CHECK OK  key works, workflow '{s['WORKFLOW_NAME']}' found, agent '{s['AGENT_NAME']}' live version {live['current_version']}")
        log(f"          saved schedule: {st.get('schedule_id') or 'none yet'}, settings STATUS={s['STATUS']} START={s['START_TIME']} STOP={s['STOP_TIME']} {s['TIMEZONE']}")
        return

    sid = st.get("schedule_id")
    info = schedule_info(o, sid) if sid else None

    if s["STATUS"] == "OFF":
        if not sid or not info:
            log("STATUS=OFF, no schedule to remove, nothing to do")
            save_state(state_path, {})
            return
        if a.dry_run:
            log(f"DRY RUN  STATUS=OFF, would delete schedule {sid}")
            return
        ok, text = o.call("delete_schedule", {"schedule_id": sid})
        if not ok:
            fail(f"could not delete schedule {sid}: {text[:300]}")
        save_state(state_path, {})
        log(f"STATUS=OFF, schedule {sid} deleted. Set STATUS=ON to start it again")
        return

    start, (ch, cm), end_date, data, options, sig = build(s, flow, agent, live)
    renew = st.get("end_date") and (dt.date.fromisoformat(st["end_date"]) - dt.date.today()).days < RENEW_WHEN_DAYS_LEFT
    if sid and is_active(info) and st.get("signature") == sig and not renew:
        log(f"no change  schedule {sid} runs daily at {s['START_TIME']} {s['TIMEZONE']}, stop {s['STOP_TIME']}, until {st.get('end_date')}")
        return

    action = "UPDATE" if sid and is_active(info) else "CREATE"
    log(f"{action}  daily at {s['START_TIME']} {s['TIMEZONE']} from {start:%Y-%m-%d}, until {end_date}, "
        f"stop {s['STOP_TIME']} {s['TIMEZONE']} (cut-off {ch:02d}:{cm:02d} Central), workflow '{s['WORKFLOW_NAME']}'")
    if a.dry_run:
        print(json.dumps({"data": data, "options": options}, indent=1))
        log("DRY RUN  nothing changed")
        return

    if action == "UPDATE":
        ok, text = o.call("update_schedule", {"schedule_id": sid, "data": data, "options": options})
        if not ok:
            fail(f"update failed: {text[:400]}")
    else:
        ok, text = o.call("create_schedule", {"name": s["SCHEDULE_NAME"], "data": data, "options": options})
        k = re.search(r'"schedule_id":\s*"([0-9a-f-]{36})"', text)
        if not ok or not k:
            fail(f"create failed: {text[:400]}")
        sid = k.group(1)

    saved = schedule_info(o, sid) or {}
    save_state(state_path, {"schedule_id": sid, "signature": sig, "end_date": end_date,
                            "updated": dt.datetime.now().isoformat(timespec="seconds")})
    log(f"SAVED  schedule {sid}, state {saved.get('state')}, next run {saved.get('next_occurrence')}, "
        f"inputs {json.dumps((saved.get('data') or {}).get('flow_input'))}")


if __name__ == "__main__":
    main()
