"""Tests of the default sound output rule. Without the rule WirePlumber takes the APE stereo-fallback sink, which has no
clock, as the default sink of the users jetson and gdm instead of the HDMI/DP sink.

- the rule's structure and match patterns against the real node names (APE from pw-cli on a Jetson Nano, HDA from the
  stock UCM tegra-hda profile naming and the ACP fallback naming);
- the ranking the rule produces with the WirePlumber 0.4.17 ALSA monitor priority formula (scripts/monitors/alsa.lua;
  rules are applied after the computed priority) and module-default-nodes' highest-priority.session choice;
- the same through a real Lua 5.4 interpreter (lua5.4 on PATH or JNR_LUA=<command>; skipped without one).
"""
import fnmatch
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import image_content as C  # noqa: E402

LUA = shlex.split(os.environ['JNR_LUA']) if os.environ.get('JNR_LUA') else ([shutil.which('lua5.4')] if shutil.which('lua5.4') else None)

# real node property sets. APE: from pw-cli on a Jetson Nano: node.name, alsa.card_name, alsa.device 0; ACP profile
# stereo-fallback. HDA: card id HDA, PCM device 3 (plughw:CARD=HDA,DEV=3 on a Jetson Nano); the stock
# Noble UCM (ucm2/conf.d/tegra-hda) names the mapping "HiFi: hw:HDA,3: sink"; the ACP fallback would name it hdmi-stereo.
APE_SINK = {'node.name': 'alsa_output.platform-sound.stereo-fallback', 'alsa.card_name': 'NVIDIA Jetson Nano APE', 'alsa.device': '0',
            'device.profile.name': 'stereo-fallback', 'api.alsa.pcm.stream': 'playback', 'media.class': 'Audio/Sink'}
APE_SOURCE = {'node.name': 'alsa_input.platform-sound.stereo-fallback', 'alsa.card_name': 'NVIDIA Jetson Nano APE', 'alsa.device': '0',
              'device.profile.name': 'stereo-fallback', 'api.alsa.pcm.stream': 'capture', 'media.class': 'Audio/Source'}
HDA_UCM = {'node.name': 'alsa_output.platform-70030000.hda.HiFi__hw_HDA_3__sink', 'alsa.card_name': 'tegra-hda', 'alsa.device': '3',
           'device.profile.name': 'HiFi: hw:HDA,3: sink', 'api.alsa.pcm.stream': 'playback', 'media.class': 'Audio/Sink'}
HDA_ACP = {'node.name': 'alsa_output.platform-70030000.hda.hdmi-stereo', 'alsa.card_name': 'tegra-hda', 'alsa.device': '3',
           'device.profile.name': 'hdmi-stereo', 'api.alsa.pcm.stream': 'playback', 'media.class': 'Audio/Sink'}
# a USB headset (analog-stereo, device 0) for the "user plugs in a USB device" case
USB = {'node.name': 'alsa_output.usb-Generic_Headset-00.analog-stereo', 'alsa.card_name': 'USB Audio', 'alsa.device': '0',
       'device.profile.name': 'analog-stereo', 'api.alsa.pcm.stream': 'playback', 'media.class': 'Audio/Sink'}


def parse_rule(text):
    """(alternatives [[(key, verb, value)]], apply_properties {key: int}) of the single table.insert rule."""
    code = '\n'.join(l for l in text.splitlines() if not l.lstrip().startswith('--'))
    m = re.fullmatch(r'\s*table\.insert\(alsa_monitor\.rules, \{\s*matches = \{(?P<m>.*?)\n  \},\s*apply_properties = \{(?P<a>.*?)\},\s*\}\)\s*', code, re.S)
    if not m:
        raise ValueError('RULE_SHAPE')
    alts = [re.findall(r'\{ "([^"]+)", "(matches|equals)", "([^"]+)" \}', blk) for blk in re.findall(r'\n    \{(.*?)\n    \},', m['m'], re.S)]
    props = {k: int(v) for k, v in re.findall(r'\["([^"]+)"\] = (\d+),', m['a'])}
    return alts, props


def constraint_ok(props, key, verb, value):
    v = props.get(key)
    if v is None:
        return False
    # WirePlumber 0.4 "matches" is g_pattern_match_simple (only * and ?); the patterns here carry no [ ]
    return fnmatch.fnmatchcase(v, value) if verb == 'matches' else v == value


def monitor_priority(p):
    """scripts/monitors/alsa.lua (WirePlumber 0.4.17) createNode priority for a node without priority.driver."""
    dev, subdev, stream, profile = p['alsa.device'], '0', p['api.alsa.pcm.stream'], p['device.profile.name']
    prio = 1000 if dev == '0' else 744
    if stream == 'capture':
        prio += 1000
    prio = prio - int(dev) * 16 - int(subdev)
    if profile.startswith('pro-'):
        prio += 500
    elif profile.startswith('analog-'):
        prio += 9
    elif profile.startswith('iec958-'):
        prio += 8
    return prio


def node_session_priority(p, rule):
    alts, props = rule
    prio = monitor_priority(p)
    if any(all(constraint_ok(p, *c) for c in alt) for alt in alts):
        prio = props.get('priority.session', prio)
    return prio


def best_sink(nodes, rule):
    """module-default-nodes find_best_media_class_node: highest priority.session (first wins a tie), no remembered choice."""
    best = None
    for n in nodes:
        if n['media.class'] != 'Audio/Sink':
            continue
        pr = node_session_priority(n, rule)
        if best is None or pr > best[0]:
            best = (pr, n['node.name'])
    return best and best[1]


class RuleShape(unittest.TestCase):
    def test_rule_structure(self):
        alts, props = parse_rule(C.WP_APE_RULE.decode())
        self.assertEqual(alts, [[('node.name', 'matches', 'alsa_output.platform-sound.*')],
                                [('alsa.card_name', 'equals', 'NVIDIA Jetson Nano APE'), ('media.class', 'equals', 'Audio/Sink')]])
        self.assertEqual(props, {'priority.driver': 100, 'priority.session': 100})
        self.assertNotIn(b'node.disabled', C.WP_APE_RULE)          # the APE sink stays listed and selectable
        self.assertNotIn(b'device.disabled', C.WP_APE_RULE)
        self.assertTrue(C.WP_APE_RULE.endswith(b'})\n'))
        self.assertEqual(C.WP_APE_RULE.decode('ascii'), C.WP_APE_RULE.decode())

    def test_matches_only_ape_playback(self):
        rule = parse_rule(C.WP_APE_RULE.decode())
        hit = lambda p: any(all(constraint_ok(p, *c) for c in alt) for alt in rule[0])   # noqa: E731
        self.assertTrue(hit(APE_SINK))
        self.assertTrue(hit(dict(APE_SINK, **{'node.name': 'alsa_output.platform-sound.stereo-fallback.2'})))   # deduplicated name
        self.assertTrue(hit(dict(APE_SINK, **{'node.name': 'alsa_output.platform-sound.pro-output-0'})))          # Pro Audio profile
        self.assertTrue(hit(dict(APE_SINK, **{'node.name': 'renamed'})))                                         # by card name
        for p in (APE_SOURCE, HDA_UCM, HDA_ACP, USB):
            self.assertFalse(hit(p), p['node.name'])


class Ranking(unittest.TestCase):
    def setUp(self):
        self.rule = parse_rule(C.WP_APE_RULE.decode())
        self.none = ([], {})

    def test_stock_ranking_reproduces_the_finding(self):
        self.assertEqual((monitor_priority(APE_SINK), monitor_priority(HDA_UCM), monitor_priority(APE_SOURCE)), (1000, 696, 2000))
        self.assertEqual(best_sink([APE_SINK, HDA_UCM], self.none), APE_SINK['node.name'])

    def test_rule_makes_hdmi_default_and_keeps_ape_otherwise(self):
        for hda in (HDA_UCM, HDA_ACP):
            self.assertEqual(best_sink([APE_SINK, APE_SOURCE, hda], self.rule), hda['node.name'])
            self.assertEqual(best_sink([hda, APE_SINK], self.rule), hda['node.name'])
        self.assertEqual(best_sink([APE_SINK, APE_SOURCE], self.rule), APE_SINK['node.name'])   # no HDMI/DP: APE stays default
        self.assertEqual(node_session_priority(APE_SOURCE, self.rule), 2000)                     # capture untouched
        self.assertEqual(node_session_priority(APE_SINK, self.rule), C.WP_APE_PRIORITY)
        # below every ALSA monitor default: max device (31) of playback is 744 - 496 = 248 > 100
        self.assertLess(C.WP_APE_PRIORITY, 744 - 31 * 16)
        self.assertEqual(best_sink([APE_SINK, HDA_UCM, USB], self.rule), USB['node.name'])     # stock behaviour for USB kept


@unittest.skipUnless(LUA, 'no Lua 5.4 interpreter (lua5.4 on PATH or JNR_LUA)')
class RealLua(unittest.TestCase):
    HARNESS = r'''
local rule_file = arg[1]
-- stand-in for the stock 50-alsa-config.lua: it creates alsa_monitor.rules with its own entries
alsa_monitor = { rules = { { matches = { { { "device.name", "matches", "alsa_card.*" } } },
                             apply_properties = { ["api.alsa.use-acp"] = true } } } }
dofile(rule_file)
assert(#alsa_monitor.rules == 2, "rule not appended")
local function glob(s, pat)
  local lp = "^" .. pat:gsub("[%^%$%(%)%%%.%[%]%+%-]", "%%%0"):gsub("%*", ".*"):gsub("%?", ".") .. "$"
  return s:match(lp) ~= nil
end
local function apply(properties)   -- monitors/alsa.lua rulesApplyProperties: rules in order, later keys win
  for _, r in ipairs(alsa_monitor.rules) do
    for _, alt in ipairs(r.matches) do
      local ok = true
      for _, c in ipairs(alt) do
        local v = properties[c[1]]
        if c[2] == "matches" then ok = ok and v ~= nil and glob(v, c[3])
        elseif c[2] == "equals" then ok = ok and v == c[3]
        else error("verb " .. c[2]) end
      end
      if ok then
        for k, v in pairs(r.apply_properties) do properties[k] = v end
        break
      end
    end
  end
end
local function node(name, card, dev, stream, profile, class)
  local properties = { ["node.name"] = name, ["alsa.card_name"] = card, ["media.class"] = class }
  -- monitors/alsa.lua 0.4.17 createNode, unchanged
  local subdev = "0"
  if not properties["priority.driver"] then
    local priority = (dev == "0") and 1000 or 744
    if stream == "capture" then priority = priority + 1000 end
    priority = priority - (tonumber(dev) * 16) - tonumber(subdev)
    if profile:find("^pro%-") then priority = priority + 500
    elseif profile:find("^analog%-") then priority = priority + 9
    elseif profile:find("^iec958%-") then priority = priority + 8 end
    properties["priority.driver"] = priority
    properties["priority.session"] = priority
  end
  apply(properties)
  print(name .. " " .. tostring(properties["priority.session"]) .. " " .. tostring(properties["priority.driver"]))
end
'''

    def run_lua(self, body):
        with tempfile.TemporaryDirectory() as d:
            rule = Path(d) / 'rule.lua'
            rule.write_bytes(C.WP_APE_RULE)
            h = Path(d) / 'harness.lua'
            h.write_text(self.HARNESS + body)
            p = subprocess.run(LUA + [str(h), str(rule)], capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            return dict((l.split()[0], tuple(int(x) for x in l.split()[1:])) for l in p.stdout.splitlines())

    def test_lua_syntax_and_priorities(self):
        got = self.run_lua('\n'.join('node(%s)' % ', '.join('"%s"' % n[k] for k in ('node.name', 'alsa.card_name', 'alsa.device', 'api.alsa.pcm.stream',
                                                                                     'device.profile.name', 'media.class'))
                                     for n in (APE_SINK, APE_SOURCE, HDA_UCM, HDA_ACP, USB)) + '\n')
        rule = parse_rule(C.WP_APE_RULE.decode())
        self.assertEqual(got[APE_SINK['node.name']], (100, 100))
        self.assertEqual(got[APE_SOURCE['node.name']], (2000, 2000))
        self.assertEqual(got[HDA_UCM['node.name']], (696, 696))
        self.assertEqual(got[HDA_ACP['node.name']], (696, 696))
        for n in (APE_SINK, APE_SOURCE, HDA_UCM, HDA_ACP, USB):   # the Python model agrees with Lua
            self.assertEqual(got[n['node.name']][0], node_session_priority(n, rule), n['node.name'])


STATUS = {'ape': '''PipeWire 'pipewire-0' [1.0.5, jetson@nano, cookie:1]
Audio
 ├─ Devices:
 │      42. Built-in Audio                      [alsa]
 │      43. tegra-hda                           [alsa]
 │
 ├─ Sinks:
 │  *   33. Built-in Audio Stereo               [vol: 0.40]
 │      52. HDMI / DisplayPort 1 Output         [vol: 1.00]
 │
 ├─ Sink endpoints:
 │
 ├─ Sources:
 │  *   34. Built-in Audio Stereo               [vol: 1.00]
 │
Video
 ├─ Devices:
 │
 ├─ Sinks:
 │
 ├─ Sources:
 │
''', 'nohdmi': '''Audio
 ├─ Sinks:
 │  *   33. Built-in Audio Stereo               [vol: 0.40]
 │
 ├─ Sources:
 │  *   34. Built-in Audio Stereo               [vol: 1.00]
'''}
STATUS['hdmi'] = STATUS['ape'].replace(' │  *   33. Built-in', ' │      33. Built-in').replace(' │      52. HDMI', ' │  *   52. HDMI')
INSPECT = {'33': 'id 33, type PipeWire:Interface:Node\n    alsa.card_name = "NVIDIA Jetson Nano APE"\n  * node.name = "alsa_output.platform-sound.stereo-fallback"\n'
                 '    priority.session = "100"\n',
           '52': 'id 52, type PipeWire:Interface:Node\n  * node.name = "alsa_output.platform-70030000.hda.HiFi__hw_HDA_3__sink"\n    priority.session = "696"\n'}


if __name__ == '__main__':
    unittest.main()
