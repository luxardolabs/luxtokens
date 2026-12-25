"""Turns the real scripts of common/base-d1001.yaml into C++ on ESPHome's own action classes, as
ESPHome's codegen does. Every lambda is the file's own text (${..} substituted).

Usage (run.sh): python gen.py <base-d1001.yaml> <out dir>
"""
import re
import sys

import yaml

SRC, OUT = sys.argv[1], sys.argv[2]
text = open(SRC).read()
# The server built into the image is a variable: scenarios.cpp has one with none.
text = text.replace('"${api_base}"', "builtin_server")
for k, v in {"fw_version": "t", "fw_build": "t", "hw_model": "D1001",
             "devicename": "luxtokens_d1001"}.items():
    text = text.replace("${%s}" % k, v)


class L(yaml.SafeLoader):
    pass


L.add_constructor("!lambda", lambda l, n: {"__lambda__": n.value})
L.add_multi_constructor("!", lambda l, s, n: None)
doc = yaml.load(text, L)
REAL = ["state_machine", "state_provision", "state_wifi_setup", "state_claiming", "state_operational",
        "config_refresh", "state_idle", "state_low_battery", "do_register"]
STUB = ["do_fetch_config", "do_post_telemetry", "do_ota", "render_screen", "fetch_overview", "rotation_start", "paint_header"]
scripts = {s["id"]: s for s in doc["script"]}
out, comps = [], []
n = 0


def ms(t):
    m = re.fullmatch(r"(\d+)\s*(ms|s|min|h)", str(t))
    return int(m[1]) * {"ms": 1, "s": 1000, "min": 60000, "h": 3600000}[m[2]]


def new(decl):
    global n
    n += 1
    out.append("static auto *a%d = %s;" % (n, decl))
    return "a%d" % n


def lam(body, ret=""):
    return "[]() %s{\n%s\n}" % (("-> %s " % ret) if ret else "", body)


def cond(c):
    if isinstance(c, dict) and "lambda" in c:
        b = c["lambda"]
        b = b["__lambda__"] if isinstance(b, dict) else b
        return new("new LambdaCondition<>(%s)" % lam(b, "bool"))
    if isinstance(c, dict) and "wifi.connected" in c:
        return new("new LambdaCondition<>([]() -> bool { return wifi::global_wifi_component->is_connected(); })")
    raise SystemExit("condition %r" % c)


def act(a):
    (k, v), = a.items()
    if k == "lambda":
        v = v["__lambda__"] if isinstance(v, dict) else v
        return new("new LambdaAction<>(%s)" % lam(v))
    if k == "script.execute":
        if isinstance(v, dict):
            v = v["id"]
        if v == "play_chime":
            return new("new LambdaAction<>([]() {})")
        return new("new LambdaAction<>([]() { %s->execute(); })" % v)
    if k == "script.stop":
        return new("new LambdaAction<>([]() { %s->stop(); })" % v)
    if k == "script.wait":
        r = new("new script::ScriptWaitAction<script::Script<>>(%s)" % v)
        comps.append(r)
        return r
    if k == "delay":
        r = new("new DelayAction<>()")
        out.append("static int s_%s = (%s->set_delay(%s), 0);" % (
            r, r, lam(v["__lambda__"], "uint32_t") if isinstance(v, dict) else "[]() -> uint32_t { return %d; }" % ms(v)))
        return r
    if k == "wait_until":
        r = new("new WaitUntilAction<>(%s)" % cond(v["condition"]))
        if "timeout" in v:
            out.append("static int s_%s = (%s->set_timeout_value([]() -> uint32_t { return %d; }), 0);" % (r, r, ms(v["timeout"])))
        comps.append(r)
        return r
    if k == "if":
        c = cond(v["condition"])
        t = [act(x) for x in v["then"]]
        e = [act(x) for x in v.get("else", [])]
        r = new("new IfAction<%s>(%s)" % ("true" if e else "false", c))
        out.append("static int s_%s = (%s->add_then({%s}), 0);" % (r, r, ", ".join(t)))
        if e:
            out.append("static int e_%s = (%s->add_else({%s}), 0);" % (r, r, ", ".join(e)))
        return r
    if k == "while":
        r = new("new WhileAction<>(%s)" % cond(v["condition"]))
        out.append("static int s_%s = (%s->add_then({%s}), 0);" % (r, r, ", ".join([act(x) for x in v["then"]])))
        return r
    if k == "logger.log":
        f = v if isinstance(v, str) else v["format"]
        return new('new LambdaAction<>([]() { note("%s"); })' % f.replace('"', '\\"').replace("%", "%%"))
    if k.startswith(("light.", "lvgl.", "update.", "output.")):
        return new("new LambdaAction<>([]() {})")
    raise SystemExit("action %s" % k)


CLS = {"single": "SingleScript", "restart": "RestartScript"}
decl = []
for s in REAL + STUB:
    mode = scripts[s].get("mode", "single") if s in scripts else "single"
    decl.append("static script::Script<> *%s = new script::%s<>();" % (s, CLS[mode]))
for s in REAL:
    acts = [act(a) for a in scripts[s]["then"]]
    out.append("static auto *au_%s = new Automation<>(%s);" % (s, s))
    out.append("static int si_%s = (au_%s->add_actions({%s}), %s->set_name(LOG_STR(\"%s\")), 0);" % (
        s, s, ", ".join(acts), s, s))
for s in STUB:
    r = new("new LambdaAction<>([]() { stub_%s(); })" % s)
    out.append("static auto *au_%s = new Automation<>(%s);" % (s, s))
    out.append("static int si_%s = (au_%s->add_actions({%s}), 0);" % (s, s, r))
# The 5 s interval that watches SETUP for WiFi.
five = [i for i in doc["interval"] if i["interval"] == "5s"][0]["then"][0]["lambda"]
out.append("static void interval_5s() {\n%s\n}" % five)
out.append("static void register_all() { %s }" % " ".join("App.register_component_(%s);" % c for c in comps))
# What lights the backlight: the brightness number's on_value, and the schedule in rotation_tick.yaml.
number = next(x for x in doc["number"] if x["id"] == "brightness_number")
open(OUT + "/gen_level.inc", "w").write(number["on_value"]["then"][0]["lambda"])
tick = open("common/d1001/rotation_tick.yaml").read()
open(OUT + "/gen_tick.inc", "w").write(
    tick[tick.index("      static uint32_t lit_at = 0;") : tick.index("      // The night clock: CLOCK alone")]
)
open(OUT + "/gen_decl.inc", "w").write("\n".join(decl) + "\n")
# id(x) for a script is its pointer, for a global the variable: shims.h defines DEREF.
body = "\n".join(out)
for s in REAL + STUB:
    body = body.replace("id(%s)." % s, "(*%s)." % s)
open(OUT + "/gen_body.inc", "w").write(body + "\n")
