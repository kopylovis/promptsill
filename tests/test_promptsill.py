import atexit
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "promptsill")
TMP = tempfile.mkdtemp(prefix="promptsill-test-")
atexit.register(shutil.rmtree, TMP, True)
sys.dont_write_bytecode = True
os.environ["XDG_CACHE_HOME"] = os.path.join(TMP, "cache")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "config")
os.environ["XDG_STATE_HOME"] = os.path.join(TMP, "state")

loader = importlib.machinery.SourceFileLoader("promptsill", SCRIPT)
spec = importlib.util.spec_from_loader("promptsill", loader)
ps = importlib.util.module_from_spec(spec)
loader.exec_module(ps)
ps.BACKGROUND = False

ESC = "\033"


def plain(text):
    return ps.ESCAPES.sub("", text)


def reset_opts(**kw):
    ps.OPTS.update({"lang": "en", "ascii": False, "color": True, "links": True, "session_name": True}, **kw)


class ClaudeWeeklyLimits(unittest.TestCase):
    def test_scoped_windows_expire_independently_and_belong_to_current_account(self):
        now = 1767225600
        def row(kind, pct, day, name=None):
            return {"kind": kind, "percent": pct, "resets_at": f"2026-01-{day:02d}T00:00:00Z",
                    "scope": {"model": {"display_name": name}}}

        rows = [row("weekly_all", 95, 4), row("weekly_scoped", 0, 2, "Fable"),
                row("weekly_scoped", 80, 3, "Sonnet"), row("weekly_scoped", None, 2, "Fable")]
        cache = {"accountUuid": "a", "fetchedAtMs": now * 1000, "utilization": {"limits": rows}}
        config = {"cachedUsageUtilization": cache, "oauthAccount": {"accountUuid": "a"}}
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": home}):
            path = Path(home) / ".claude.json"
            path.write_text(json.dumps(config))
            limits = ps.claude_weekly_limits(now)
            self.assertEqual(limits["seven_day_fable"], {"used_percentage": 0, "resets_at": now + 86400})
            self.assertEqual(limits["seven_day"]["used_percentage"], 95)
            self.assertNotIn("seven_day_fable", ps.claude_weekly_limits(now + 86400))
            reset_opts()
            data = {"rate_limits": {"seven_day": {"used_percentage": 42}}}
            line = plain(ps.fit(ps.claude_line(data, now), 0))
            self.assertIn("week 42%", line)
            self.assertIn("Fable week 0%", line)
            self.assertNotIn("Fable", plain(ps.fit(ps.claude_line(dict(data, product="antigravity"), now), 0)))
            config["oauthAccount"]["accountUuid"] = "b"
            path.write_text(json.dumps(config))
            self.assertEqual(ps.claude_weekly_limits(now), {})


class Codex(unittest.TestCase):
    def test_installer_preserves_custom_fields_and_writes_defaults(self):
        for tui in ({"status_line": []}, {"status_line": ["model"]}, {"status_line": ps.CODEX_FOOTER},
                    {"status_line": ps.OLD_CODEX_FOOTER}, None):
            with self.subTest(tui=tui):
                should_write = tui is None or tui["status_line"] == ps.OLD_CODEX_FOOTER
                server = MagicMock()
                server.__enter__.return_value = server
                server.stdin = io.StringIO()
                server.stdout = iter(json.dumps(reply) for reply in (
                    {"id": 1, "result": {}},
                    {"id": 2, "result": {"config": {"tui": tui},
                                         "layers": [{"name": {"type": "user"}, "version": "version"}]}},
                    {"id": 3, "result": {"status": "ok"}},
                ))
                with patch.object(ps.shutil, "which", return_value="/test/codex"), \
                     patch.object(ps.subprocess, "Popen", return_value=server):
                    self.assertEqual(ps.install_codex_footer(), should_write)
                requests = [json.loads(line) for line in server.stdin.getvalue().splitlines()]
                writes = [request["params"] for request in requests if request["method"] == "config/value/write"]
                if should_write:
                    self.assertEqual(writes[0]["keyPath"], "tui.status_line")
                    self.assertEqual(writes[0]["value"], ps.CODEX_FOOTER)
                    self.assertEqual(writes[0]["expectedVersion"], "version")
                else:
                    self.assertEqual(writes, [])

    def test_snapshot_uses_requested_session_and_keeps_latest_metrics(self):
        reset_opts()
        sid = "11111111-2222-4333-8444-555555555555"
        with tempfile.TemporaryDirectory(dir=TMP) as home, patch.dict(os.environ, {"CODEX_HOME": home}):
            sessions = Path(home) / "sessions/2026/11/17"
            sessions.mkdir(parents=True)
            folder = Path(home) / "repo"
            folder.mkdir()
            path = sessions / f"rollout-2026-11-17T00-00-00-{sid}.jsonl"
            rate = {"primary": {"window_minutes": 300, "used_percent": 25, "resets_at": int(time.time()) + 3600}}
            events = [{"type": "session_meta", "payload": {"cwd": str(folder), "id": sid}},
                      {"type": "turn_context", "payload": {"model": "gpt-test", "effort": "high"}},
                      {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": rate,
                       "info": {"model_context_window": 10000,
                                "last_token_usage": {"total_tokens": 4000, "cached_input_tokens": 2000},
                                "total_token_usage": {"total_tokens": 18000}}}},
                      {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": None}}]
            path.write_text("\n".join(map(json.dumps, events)) + "\n{partial")
            self.assertEqual(ps.codex_snapshot(home, None), {"cwd": home})
            data = ps.codex_snapshot(home, sid)
            self.assertEqual(data, ps.codex_snapshot(os.path.realpath(folder), None))
            line = plain(ps.fit(ps.codex_line(data), 0))
            for text in ("Codex", "gpt-test high", "context", "40%", "5h", "25%", "cached 2k", "18k session tokens"):
                self.assertIn(text, line)

    def test_watch_redraws_updated_metrics_and_restores_terminal(self):
        output = io.StringIO()
        output.isatty = lambda: True
        with patch.object(ps.sys, "stdout", output), \
             patch.object(ps, "codex_snapshot", return_value={}), \
             patch.object(ps, "render_codex", side_effect=["first\nproject", "second\nproject"]), \
             patch.object(ps.time, "sleep", side_effect=[None, KeyboardInterrupt]):
            self.assertEqual(ps.watch_codex("/test", None), 0)
        string = output.getvalue()
        self.assertIn("\033[H\033[Jfirst\nproject", string)
        self.assertIn("\033[H\033[Jsecond\nproject", string)
        self.assertTrue(string.startswith("\033[?1049h\033[?25l"))
        self.assertTrue(string.endswith("\033[?25h\033[?1049l"))


class Render(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def test_labels_follow_language(self):
        d = {"context_window": {"used_percentage": 42}, "workspace": {"current_dir": TMP}}
        self.assertIn("context", plain(ps.render(d)))
        reset_opts(lang="ru")
        self.assertIn("контекст", plain(ps.render(d)))

    def test_language_from_locale_and_override(self):
        env = {k: os.environ.pop(k, None) for k in ("LC_ALL", "LC_MESSAGES", "LANG", "PROMPTSILL_LANG")}
        try:
            os.environ["LANG"] = "ru_RU.UTF-8"
            ps.configure()
            self.assertEqual(ps.OPTS["lang"], "ru")
            os.environ["LC_ALL"] = "en_US.UTF-8"
            ps.configure()
            self.assertEqual(ps.OPTS["lang"], "en")
            ps.configure("ru")
            self.assertEqual(ps.OPTS["lang"], "ru")
            os.environ["PROMPTSILL_LANG"] = "ru"
            ps.configure()
            self.assertEqual(ps.OPTS["lang"], "ru")
        finally:
            for k, v in env.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v

    def test_no_color(self):
        os.environ["NO_COLOR"] = "1"
        try:
            ps.configure("en")
            line = ps.render({"model": {"display_name": "Opus"}, "context_window": {"used_percentage": 90},
                              "workspace": {"current_dir": TMP}})
            self.assertNotIn(ESC + "[", line)
        finally:
            del os.environ["NO_COLOR"]

    def test_empty_input(self):
        self.assertIsInstance(ps.render({}), str)

    def test_wrong_types_never_blank_the_line(self):
        good = {"model": {"display_name": "Opus"}, "context_window": {"used_percentage": 42},
                "workspace": {"current_dir": ROOT}}
        odd = [None, 5, "x", [1], {"a": [1]}, 1e20, True]
        keys = ["model", "context_window", "workspace", "pr", "worktree", "rate_limits", "prompt_cache", "effort",
                "session_id", "transcript_path", "cwd", "fast_mode"]
        for key in keys:
            for value in odd:
                d = dict(good, **{key: value})
                out = plain(ps.render(d, 200))
                if key != "model":
                    self.assertIn("Opus", out, (key, value))
        limits = {"five_hour": {"used_percentage": 50, "resets_at": 1e20},
                  "spend_limit": {"used": 1, "limit": 2, "period": [1]}}
        self.assertIn("context", plain(ps.render(dict(good, rate_limits=limits), 200)))

    def test_odd_package_json(self):
        folder = tempfile.mkdtemp(dir=TMP)
        with open(os.path.join(folder, "package.json"), "w") as f:
            json.dump({"dependencies": ["vite"], "scripts": "dev", "engines": "node 20"}, f)
        self.assertEqual(ps.project(folder)["kinds"], ["web"])
        self.assertIsNone(ps.node_check(folder))

    def test_fit_shortens_then_drops(self):
        parts = [(1, "context ██▏░░ 42%", "context 42%"), (3, "week 35%, resets Sun 14:00", "week 35%"),
                 (2, "proxy")]
        self.assertEqual(plain(ps.fit(parts, 0)), "context ██▏░░ 42% · week 35%, resets Sun 14:00 · proxy")
        self.assertEqual(plain(ps.fit(parts, 40)), "context ██▏░░ 42% · week 35% · proxy")
        self.assertEqual(plain(ps.fit(parts, 34)), "context 42% · week 35% · proxy")
        self.assertEqual(plain(ps.fit(parts, 30)), "context 42% · proxy")
        self.assertEqual(plain(ps.fit(parts, 10)), "context 42%")
        self.assertEqual(plain(ps.fit(parts, 4)), "context 42%")

    def test_fit_drops_extras_before_shortening_limits(self):
        parts = [(3, "Opus high", "Opus"), (4, "session name"), (1, "5h ▎ 4%, resets at 19:40", "5h 4%"),
                 (3, "week 36%, resets Sun 14:00", "week 36%"), (4, "other-session done"), (5, "8m")]
        self.assertEqual(plain(ps.fit(parts, 84)), "Opus high · session name · 5h ▎ 4%, resets at 19:40 · "
                                                   "week 36%, resets Sun 14:00")
        self.assertEqual(plain(ps.fit(parts, 75)), "Opus high · 5h ▎ 4%, resets at 19:40 · week 36%, resets Sun 14:00")

    def test_wide_characters(self):
        self.assertEqual(ps.visible("main"), 4)
        self.assertEqual(ps.visible("機能"), 4)
        self.assertEqual(ps.visible("fix 🚀"), 6)
        self.assertEqual(ps.visible("café"), 4)
        self.assertEqual(ps.visible("e\u0301"), 1)
        parts = [(1, "context 42%"), (3, "機能ブランチ")]
        self.assertEqual(plain(ps.fit(parts, 4 + 11 + 3 + 11)), "context 42%")
        self.assertEqual(plain(ps.fit(parts, 4 + 11 + 3 + 12)), "context 42% · 機能ブランチ")

    def test_fit_ignores_link_width(self):
        reset_opts()
        linked = ps.link("main", "https://example.com/" + "x" * 200)
        self.assertEqual(ps.visible(linked), 4)
        self.assertEqual(plain(ps.fit([(1, linked), (2, "abc")], 20)), "main · abc")


class Context(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def test_tokens_next_to_the_bar(self):
        part = ps.context_part({"context_window": {"used_percentage": 42, "total_input_tokens": 420000,
                                                   "context_window_size": 1000000}})
        self.assertTrue(plain(part[1]).endswith("42% 420k/1M"), plain(part[1]))
        self.assertEqual(plain(part[2]), "context 42%")

    def test_share_of_the_full_window_when_claude_counts_to_auto_compact(self):
        part = ps.context_part({"context_window": {"used_percentage": 83, "total_input_tokens": 331547,
                                                   "context_window_size": 1000000}})
        self.assertEqual(plain(part[1]), f"context {plain(ps.bar(33.15, ''))} 33% 332k/1M")
        self.assertEqual(plain(part[2]), "context 33%")
        # the color goes by the same 33%, not by Claude's 83%
        self.assertEqual(part[2], "context 33%")
        full = ps.context_part({"context_window": {"used_percentage": 100, "total_input_tokens": 850000,
                                                   "context_window_size": 1000000}})
        self.assertIn(ps.color("85%", ps.RED), full[1])

    def test_without_token_counts(self):
        part = ps.context_part({"context_window": {"used_percentage": 8, "total_input_tokens": 0,
                                                   "context_window_size": 200000}})
        self.assertTrue(plain(part[1]).endswith("8%"), plain(part[1]))

    def test_short_tokens(self):
        self.assertEqual([ps.short_tokens(n) for n in (15500, 200000, 1000000, 1250000)],
                         ["16k", "200k", "1M", "1.2M"])


class Modes(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def texts(self, d):
        return [plain(p[1]) for p in ps.mode_parts(d)]

    def test_plain_session_shows_nothing(self):
        self.assertEqual(self.texts({"output_style": {"name": "default"}, "thinking": {"enabled": True}}), [])

    def test_everything_unusual(self):
        d = {"vim": {"mode": "NORMAL"}, "agent": {"name": "security-reviewer"}, "output_style": {"name": "Explanatory"},
             "thinking": {"enabled": False}}
        self.assertEqual(self.texts(d), ["NORMAL", "agent security-reviewer", "style Explanatory", "thinking off"])
        reset_opts(lang="ru")
        self.assertEqual(self.texts(d), ["NORMAL", "агент security-reviewer", "стиль Explanatory",
                                         "thinking выключен"])


class SessionInfo(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def test_name(self):
        self.assertEqual(plain(ps.name_part({"session_name": "checkout\x1b[31m redesign"})[1]), "checkout[31m redesign")
        self.assertIsNone(ps.name_part({}))

    def test_long_name_is_cut_on_a_word(self):
        name = plain(ps.name_part({"session_name": "Проверка прокси-соединения сессий claudemeister"})[1])
        self.assertEqual(name, "Проверка прокси-соединения…")
        reset_opts(session_name=False)
        self.assertIsNone(ps.name_part({"session_name": "x"}))

    def test_lines_and_duration(self):
        parts = ps.work_done_parts({"cost": {"total_lines_added": 156, "total_lines_removed": 23,
                                             "total_duration_ms": 2 * 3600000 + 15 * 60000}})
        self.assertEqual([plain(p[1]) for p in parts], ["+156 −23", "2h 15m"])
        parts = ps.work_done_parts({"cost": {"total_lines_added": 0, "total_lines_removed": 0,
                                             "total_duration_ms": 30000}})
        self.assertEqual(parts, [])
        reset_opts(lang="ru")
        parts = ps.work_done_parts({"cost": {"total_duration_ms": 45 * 60000}})
        self.assertEqual([plain(p[1]) for p in parts], ["45 мин"])


class Model(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def test_effort_and_fast(self):
        d = {"model": {"display_name": "Opus 5.5"}, "effort": {"level": "xhigh"}, "fast_mode": True}
        part = ps.model_part(d)
        self.assertEqual(plain(part[1]), "Opus 5.5 xhigh fast")
        self.assertEqual(plain(part[2]), "Opus 5.5")

    def test_plain_model(self):
        self.assertEqual(plain(ps.model_part({"model": {"display_name": "Haiku"}, "fast_mode": False})[1]), "Haiku")
        self.assertIsNone(ps.model_part({}))


class Bars(unittest.TestCase):
    def setUp(self):
        reset_opts(color=False)

    def test_eighths(self):
        self.assertEqual(ps.bar(0), "░░░░░")
        self.assertEqual(ps.bar(100), "█████")
        self.assertEqual(ps.bar(42), "██▏░░")
        self.assertEqual(ps.bar(50), "██▌░░")

    def test_colored_bar_uses_track_background(self):
        reset_opts(color=True)
        self.assertEqual(ps.bar(42, ps.RED), "\033[31;48;5;240m██▏  \033[0m")
        self.assertEqual(ps.visible(ps.bar(42)), 5)

    def test_ascii(self):
        reset_opts(color=False, ascii=True)
        self.assertEqual(ps.bar(42), "[##---]")


class Pace(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def lim(self, pct, left):
        return {"used_percentage": pct, "resets_at": self.now + left}

    now = 1_800_000_000

    def test_heavy_early_use_is_red(self):
        p = ps.pace(self.lim(60, 4 * 3600), 5 * 3600, self.now)
        self.assertAlmostEqual(p["ahead"], 40)
        self.assertTrue(p["runs_out"] < self.now + 4 * 3600)
        self.assertEqual(ps.pace_level(60, p), ps.RED)

    def test_same_use_late_is_fine(self):
        p = ps.pace(self.lim(60, 600), 5 * 3600, self.now)
        self.assertLess(p["ahead"], 0)
        self.assertIsNone(p["runs_out"])
        self.assertEqual(ps.pace_level(60, p), "")

    def test_slightly_ahead_is_yellow(self):
        p = ps.pace(self.lim(65, 2.5 * 3600), 5 * 3600, self.now)
        self.assertEqual(ps.pace_level(65, p), ps.YELLOW)

    def test_too_early_falls_back_to_percent(self):
        self.assertIsNone(ps.pace(self.lim(10, 5 * 3600 - 300), 5 * 3600, self.now))
        self.assertEqual(ps.pace_level(10, None), "")
        self.assertEqual(ps.pace_level(75, None), ps.YELLOW)

    def test_limit_part_marks_pace(self):
        part = ps.limit_part("five_hour", self.lim(60, 4 * 3600), self.now)
        text = plain(part[1])
        self.assertIn("60% +40%", text)
        self.assertIn("runs out", text)
        self.assertIn("resets", text)
        self.assertEqual(plain(part[2]), "5h 60% +40%")

    def test_spend_limit_in_dollars(self):
        lim = {"used_percentage": 24, "resets_at": self.now + 20 * 86400, "used_usd": 12.4, "limit_usd": 50,
               "period": "monthly"}
        self.assertEqual(plain(ps.limit_part("spend_limit", lim, self.now)[1]), "spend $12/$50")
        lim = {"used_percentage": 80, "resets_at": self.now + 20 * 3600, "period": "daily"}
        text = plain(ps.limit_part("spend_limit", lim, self.now)[1])
        self.assertTrue(text.startswith("spend 80% +63%, runs out"), text)
        lim = {"used_percentage": 95, "resets_at": self.now + 3600}
        self.assertIn(ESC + "[31m", ps.limit_part("spend_limit", lim, self.now)[1])

    def test_week_shows_reset_when_calm(self):
        part = ps.limit_part("seven_day", self.lim(20, 3 * 86400), self.now)
        self.assertTrue(plain(part[1]).startswith("week 20%, resets "), plain(part[1]))
        self.assertEqual(plain(part[2]), "week 20%")


class Cache(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def test_hidden_while_far_from_expiry(self):
        c = {"caching_observed": True, "warm": True, "ttl": "5m", "expires_at": 1000 + 200, "requests": 3}
        self.assertIsNone(ps.cache_part(c, 1000))

    def test_countdown_near_expiry(self):
        c = {"caching_observed": True, "warm": True, "ttl": "5m", "expires_at": 1000 + 40, "requests": 3}
        self.assertEqual(plain(ps.cache_part(c, 1000)[1]), "cache 40s")

    def test_one_hour_ttl_warns_earlier(self):
        c = {"caching_observed": True, "warm": True, "ttl": "1h", "expires_at": 1000 + 300, "requests": 3}
        self.assertEqual(plain(ps.cache_part(c, 1000)[1]), "cache 5m")

    def test_expired(self):
        c = {"caching_observed": True, "warm": False, "ttl": "5m", "expires_at": None, "requests": 3}
        self.assertEqual(plain(ps.cache_part(c, 1000)[1]), "cache expired")

    def test_expired_with_cost(self):
        c = {"caching_observed": True, "warm": False, "expires_at": None, "requests": 3,
             "recache_tokens_if_cold": 184000}
        part = ps.cache_part(c, 1000)
        self.assertEqual(plain(part[1]), "cache expired (184k tokens)")
        self.assertIn(ESC + "[33m", part[1])
        self.assertEqual(plain(part[2]), "cache expired")
        c["recache_tokens_if_cold"] = 20000
        self.assertIn(ESC + "[2m", ps.cache_part(c, 1000)[1])

    def test_recent_miss_with_cause(self):
        c = {"caching_observed": True, "warm": True, "ttl": "5m", "expires_at": 1000 + 250, "requests": 3,
             "last_miss_at": 1000 - 30, "last_miss_cause": {"causes": ["tools_changed", "unknown"]}}
        self.assertEqual(plain(ps.cache_part(c, 1000)[1]), "cache reset: tools changed")
        reset_opts(lang="ru")
        self.assertEqual(plain(ps.cache_part(c, 1000)[1]), "кэш сброшен: сменились инструменты")
        reset_opts()
        c["last_miss_at"] = 1000 - 600
        self.assertIsNone(ps.cache_part(c, 1000))
        c["last_miss_at"], c["last_miss_cause"] = 1000 - 30, {"causes": ["ttl_expired_5m"]}
        self.assertIsNone(ps.cache_part(c, 1000))

    def test_no_caching(self):
        self.assertIsNone(ps.cache_part({"caching_observed": False}, 1000))
        self.assertIsNone(ps.cache_part(None, 1000))


class CacheFiles(unittest.TestCase):
    def test_long_paths_do_not_collide(self):
        cwd = "/" + "x" * 300
        self.assertNotEqual(ps.cache_path("git-" + cwd), ps.cache_path("project-" + cwd))
        self.assertNotEqual(ps.cache_path("git-/a/b_c"), ps.cache_path("git-/a/b/c"))
        self.assertLess(len(os.path.basename(ps.cache_path("project-" + cwd))), 40)
        self.assertTrue(ps.cache_path("machine").endswith("/machine.json"))

    def test_cached_round_trip(self):
        calls = []
        fn = lambda: calls.append(1) or {"branch": "фича"}
        self.assertEqual(ps.cached("git-/tmp/round-trip", 60, fn), {"branch": "фича"})
        self.assertEqual(ps.cached("git-/tmp/round-trip", 60, fn), {"branch": "фича"})
        self.assertEqual(len(calls), 1)

    def test_stale_value_now_fresh_one_in_background(self):
        path = ps.cache_path("disk")
        ps.write_json(path, 1)
        os.utime(path, (time.time() - 100,) * 2)
        ps.BACKGROUND = True
        try:
            self.assertEqual(ps.cached("disk", 30, lambda: self.fail("computed on the hot path"), background=True), 1)
        finally:
            ps.BACKGROUND = False
        for _ in range(100):
            if not os.path.exists(path + ".lock"):
                break
            time.sleep(0.05)
        self.assertFalse(os.path.exists(path + ".lock"))
        with open(path) as f:
            self.assertNotEqual(json.load(f), 1)
        self.assertLess(time.time() - os.path.getmtime(path), 30)

    def test_too_stale_is_computed_now(self):
        path = ps.cache_path("power")
        ps.write_json(path, {"old": True})
        os.utime(path, (time.time() - 30 - ps.STALE_SERVED - 5,) * 2)
        ps.BACKGROUND = True
        try:
            self.assertEqual(ps.cached("power", 30, lambda: {"new": True}, background=True), {"new": True})
        finally:
            ps.BACKGROUND = False

    def test_prune_drops_stale_files_once_a_day(self):
        os.makedirs(ps.CACHE, exist_ok=True)
        old, fresh = os.path.join(ps.CACHE, "old.json"), os.path.join(ps.CACHE, "fresh.json")
        for path in (old, fresh):
            with open(path, "w") as f:
                f.write("{}")
        os.utime(old, (time.time() - 2 * 86400,) * 2)
        stamp = os.path.join(ps.CACHE, ".pruned")
        if os.path.exists(stamp):
            os.remove(stamp)
        ps.prune()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(fresh))
        with open(old, "w") as f:
            f.write("{}")
        os.utime(old, (time.time() - 2 * 86400,) * 2)
        ps.prune()
        self.assertTrue(os.path.exists(old))


class CacheHealth(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def part(self, **kw):
        cache = dict({"caching_observed": True, "requests": 14, "hit_ratio": 0.91, "misses": 0}, **kw)
        p = ps.cache_health_part(cache)
        return plain(p[1]) if p else None

    def test_healthy_cache_is_quiet(self):
        self.assertIsNone(self.part())
        self.assertIsNone(self.part(misses=2))
        self.assertIsNone(self.part(hit_ratio=0.3, requests=3))

    def test_low_hits_or_many_misses(self):
        self.assertEqual(self.part(hit_ratio=0.72, misses=2), "cache hits 72%, 2 misses")
        self.assertEqual(self.part(misses=4), "cache hits 91%, 4 misses")
        reset_opts(lang="ru")
        self.assertEqual(self.part(hit_ratio=0.4), "кэш попаданий 40%")


class Update(unittest.TestCase):
    def setUp(self):
        reset_opts()
        ps.write_json(ps.cache_path("claude"), "2.1.300")

    def test_newer_install_asks_for_restart(self):
        self.assertEqual(plain(ps.update_part({"version": "2.1.293"})[1]), "2.1.300 installed, restart")
        self.assertIsNone(ps.update_part({"version": "2.1.300"}))
        self.assertIsNone(ps.update_part({"version": "2.2.0"}))
        self.assertIsNone(ps.update_part({}))
        # agy: version is the Antigravity CLI version, not compared with Claude Code
        self.assertIsNone(ps.update_part({"version": "1.5.20", "product": "antigravity"}))

    def test_version_order(self):
        self.assertLess(ps.version_tuple("2.1.99"), ps.version_tuple("2.1.100"))


class Subagents(unittest.TestCase):
    now = 1_800_000_000

    def setUp(self):
        reset_opts()

    def row(self, cols=120, **kw):
        task = dict({"id": "a1", "agentType": "Explore", "status": "running", "description": "Find config files",
                     "startTime": (self.now - 83) * 1000, "model": "claude-sonnet-5-5", "effort": "high",
                     "contextWindowSize": 200000, "tokenCount": 68000, "tokenSamples": [1000, 30000, 68000]}, **kw)
        return plain(ps.subagent_row(task, cols, self.now))

    def test_full_row(self):
        self.assertEqual(self.row(), "Explore · Find config files · Sonnet 5.5 high · 1m · ▁▄█ 68k 34%")

    def test_finished_and_narrow(self):
        self.assertEqual(self.row(status="completed", tokenSamples=[]),
                         "Explore · Find config files · done · Sonnet 5.5 high · 68k 34%")
        narrow = self.row(cols=40)
        self.assertLessEqual(ps.visible(narrow), 40, narrow)
        self.assertTrue(narrow.endswith("68k 34%"), narrow)

    def test_model_names(self):
        self.assertEqual([ps.model_name(m) for m in ("claude-opus-5-5", "claude-haiku-4-5-20251001", "gpt-x", None)],
                         ["Opus 5.5", "Haiku 4.5", "gpt-x", ""])

    def test_cli_writes_one_json_line_per_task(self):
        stdin = json.dumps({"columns": 100, "tasks": [{"id": "x", "agentType": "Explore", "status": "running"},
                                                       {"no": "id"}, "junk"]})
        r = cli("subagents", stdin=stdin)
        lines = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual([o["id"] for o in lines], ["x"])
        self.assertEqual(cli("subagents", stdin="garbage").returncode, 0)


class Activity(unittest.TestCase):
    def setUp(self):
        reset_opts()
        self.path = os.path.join(tempfile.mkdtemp(dir=TMP), "t.jsonl")

    def write(self, *entries):
        with open(self.path, "w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def use(self, tid, name, inp):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": name,
                                                              "input": inp}]}}

    def result(self, tid):
        return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid}]}}

    def texts(self):
        return [plain(p[1]) for p in ps.activity_parts({"transcript_path": self.path})]

    def test_todo_progress_and_tool_in_flight(self):
        todos = [{"content": "Write tests", "activeForm": "Writing tests", "status": "completed"},
                 {"content": "Run tests", "activeForm": "Running tests", "status": "in_progress"},
                 {"content": "Commit", "activeForm": "Committing", "status": "pending"}]
        self.write(self.use("t1", "TodoWrite", {"todos": todos}), self.result("t1"),
                   self.use("t2", "Bash", {"command": "make test", "description": "Run the test suite"}))
        self.assertEqual(self.texts(), ["todo 1/3: Running tests", "Bash: Run the test suite"])

    def test_finished_tool_and_finished_list_are_quiet(self):
        todos = [{"content": "A", "status": "completed"}]
        self.write(self.use("t1", "TodoWrite", {"todos": todos}), self.result("t1"),
                   self.use("t2", "Edit", {"file_path": "/w/promptsill"}), self.result("t2"))
        self.assertEqual(self.texts(), [])

    def test_labels(self):
        self.assertEqual(ps.tool_label("Edit", {"file_path": "/w/src/app.py"}), "Edit: app.py")
        self.assertEqual(ps.tool_label("mcp__github__create_pull_request", {}), "github: create_pull_request")
        self.assertEqual(ps.tool_label("Agent", {"description": "Review code", "prompt": "long"}),
                         "Agent: Review code")

    def test_missing_transcript(self):
        self.assertEqual(ps.activity_parts({"transcript_path": "/nope.jsonl"}), [])


class Links(unittest.TestCase):
    def test_remote_to_web(self):
        self.assertEqual(ps.web_url("git@github.com:kopylovis/promptsill.git"), "https://github.com/kopylovis/promptsill")
        self.assertEqual(ps.web_url("https://user:token@github.com/a/b.git"), "https://github.com/a/b")
        self.assertEqual(ps.web_url("ssh://git@gitlab.com:2222/g/sub/r.git"), "https://gitlab.com/g/sub/r")
        self.assertIsNone(ps.web_url("/local/path/repo"))
        self.assertIsNone(ps.web_url(""))

    def test_branch_url(self):
        self.assertEqual(ps.branch_url("https://github.com/a/b", "feat/x", True), "https://github.com/a/b/tree/feat/x")
        self.assertEqual(ps.branch_url("https://gitlab.com/a/b", "dev", True), "https://gitlab.com/a/b/-/tree/dev")
        self.assertEqual(ps.branch_url("https://github.com/a/b", "local", False), "https://github.com/a/b")

    def test_pr_link_wins(self):
        reset_opts()
        g = {"branch": "feat", "ahead": 0, "behind": 0, "upstream": True, "changed": 0}
        d = {"pr": {"url": "https://github.com/a/b/pull/7"}}
        self.assertIn("pull/7", ps.branch_part(g, {"repo": "https://github.com/a/b"}, d)[1])
        reset_opts(links=False)
        self.assertNotIn(ESC + "]8", ps.branch_part(g, {"repo": "https://github.com/a/b"}, d)[1])

    def test_review_state(self):
        reset_opts()
        d = {"pr": {"number": 7, "url": "https://github.com/a/b/pull/7", "review_state": "changes_requested"}}
        part = ps.review_part(d)
        self.assertEqual(plain(part[1]), "changes requested")
        self.assertIn(ESC + "[31m", part[1])
        self.assertIn("pull/7", part[1])
        self.assertEqual(plain(ps.review_part({"pr": {"review_state": "approved"}})[1]), "approved")
        self.assertIsNone(ps.review_part({"pr": {"review_state": "pending"}}))
        self.assertIsNone(ps.review_part({}))

    def test_worktree(self):
        reset_opts()
        g = {"branch": "feat-x"}
        self.assertEqual(plain(ps.worktree_part({"worktree": {"name": "feat-x"}}, g)[1]), "worktree")
        self.assertEqual(plain(ps.worktree_part({"workspace": {"git_worktree": "wt2"}}, g)[1]), "worktree wt2")
        self.assertIsNone(ps.worktree_part({"workspace": {}}, g))

    def test_repo_from_claude_json(self):
        d = {"workspace": {"repo": {"host": "github.com", "owner": "o", "name": "r"}}}
        self.assertEqual(ps.repo_url(d, {"repo": None}), "https://github.com/o/r")


class Daemons(unittest.TestCase):
    def test_names(self):
        self.assertEqual(ps.daemon_names(2, 1), "Gradle 2 + Kotlin 1")
        self.assertEqual(ps.daemon_names(0, 1), "Kotlin 1")
        self.assertEqual(ps.daemon_names(3, 0), "Gradle 3")
        self.assertEqual(ps.daemon_names(0, 0), "")

    def test_counts_from_ps(self):
        out = ("2071552 /usr/bin/java -cp gradle-daemon-main-9.8.0.jar org.gradle.launcher.daemon.bootstrap.GradleDaemon 9.8.0\n"
               "30000 /usr/bin/java -cp kotlin-daemon.jar org.jetbrains.kotlin.daemon.KotlinCompileDaemon\n"
               "1000 /bin/zsh\n")
        real = ps.run
        ps.run = lambda cmd, **kw: out
        try:
            m = ps.processes()
        finally:
            ps.run = real
        self.assertEqual((m["gradle"], m["kotlin"]), (1, 1))
        self.assertEqual(m["daemon_mem"], (2071552 + 30000) * 1024)


class RemoteControl(unittest.TestCase):
    def setUp(self):
        reset_opts()
        self.dir = tempfile.mkdtemp(dir=TMP)
        os.makedirs(os.path.join(self.dir, "sessions"))
        os.environ["CLAUDE_CONFIG_DIR"] = self.dir
        os.environ.pop("CLAUDE_CODE_BRIDGE_SESSION_ID", None)

    def tearDown(self):
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CLAUDE_CODE_BRIDGE_SESSION_ID", None)

    def put(self, pid, **data):
        with open(os.path.join(self.dir, "sessions", f"{pid}.json"), "w") as f:
            json.dump({"pid": pid, **data}, f)

    def test_on_from_registry(self):
        self.put(os.getpid(), sessionId="s1", bridgeSessionId="session_01ABC", messagingSocketPath="/tmp/x.sock")
        sessions = ps.live_sessions()
        self.assertNotIn("messagingSocketPath", sessions[0])
        self.assertEqual(ps.remote_control({"session_id": "s1"}, sessions), "session_01ABC")

    def test_off_when_registry_has_no_bridge(self):
        self.put(os.getpid(), sessionId="s1")
        os.environ["CLAUDE_CODE_BRIDGE_SESSION_ID"] = "session_stale"
        self.assertIsNone(ps.remote_control({"session_id": "s1"}, ps.live_sessions()))

    def test_env_when_no_registry(self):
        os.environ["CLAUDE_CODE_BRIDGE_SESSION_ID"] = "session_01XYZ"
        self.assertEqual(ps.remote_control({"session_id": "s1"}, []), "session_01XYZ")

    def test_dead_and_broken_entries_skipped(self):
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        self.put(dead.pid, sessionId="s1", bridgeSessionId="session_dead")
        with open(os.path.join(self.dir, "sessions", "9.json"), "w") as f:
            f.write("{")
        self.assertEqual(ps.live_sessions(), [])

    def test_bad_id_ignored(self):
        self.assertIsNone(ps.remote_control({"session_id": "s1"},
                                            [{"sessionId": "s1", "bridgeSessionId": "../../evil?x=1"}]))

    def test_part_links_to_session(self):
        self.put(os.getpid(), sessionId="s1", bridgeSessionId="session_01ABC")
        ps.cached = lambda name, ttl, fn, real=ps.cached: fn() if name == "sessions" else real(name, ttl, fn)
        try:
            part = ps.remote_part({"session_id": "s1"})
        finally:
            ps.cached = ps.cached.__defaults__[0]
        self.assertEqual(plain(part[1]), "remote control")
        self.assertIn("https://claude.ai/code/session_01ABC", part[1])
        self.assertEqual(plain(part[2]), "RC")


class ContextFile(unittest.TestCase):
    SID = "4d59f0e6-1162-4626-9484-617dc928fc6e"

    def setUp(self):
        shutil.rmtree(os.path.join(ps.CACHE, "context"), ignore_errors=True)

    def status(self, size=1000000, used=279000):
        return {"session_id": self.SID, "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
                "context_window": {"used_percentage": 27.9, "context_window_size": size, "total_input_tokens": used}}

    def test_window_lands_in_a_file_per_session(self):
        ps.remember_context(self.status())
        with open(ps.context_file(self.SID)) as f:
            self.assertEqual(json.load(f), {"size": 1000000, "used": 279000, "model": "claude-opus-5-5"})

    def test_same_numbers_do_not_rewrite(self):
        ps.remember_context(self.status())
        path = ps.context_file(self.SID)
        os.utime(path, (1, 1))
        ps.remember_context(self.status())
        self.assertEqual(os.path.getmtime(path), 1)
        ps.remember_context(self.status(used=300000))
        self.assertGreater(os.path.getmtime(path), 1)

    def test_odd_session_or_no_window_writes_nothing(self):
        ps.remember_context({"session_id": "../../etc", "context_window": {"context_window_size": 10}})
        ps.remember_context({"session_id": self.SID})
        self.assertFalse(os.path.exists(os.path.join(ps.CACHE, "context")))

    def test_prune_drops_old_context_files(self):
        ps.remember_context(self.status())
        path = ps.context_file(self.SID)
        os.utime(path, (1, 1))
        stamp = os.path.join(ps.CACHE, ".pruned")
        if os.path.exists(stamp):
            os.remove(stamp)
        ps.prune()
        self.assertFalse(os.path.exists(path))


class LimitsFile(unittest.TestCase):
    def setUp(self):
        if os.path.exists(ps.limits_file()):
            os.remove(ps.limits_file())

    def status(self, five=16.04, week=40):
        return {"rate_limits": {"five_hour": {"used_percentage": five, "resets_at": 1797160800},
                                "seven_day": {"used_percentage": week, "resets_at": 1797440400},
                                "spend_limit": {"used_percentage": 3}}}

    def test_windows_land_in_one_file(self):
        ps.remember_limits(self.status(), now=100)
        with open(ps.limits_file()) as f:
            self.assertEqual(json.load(f), {"five_hour": {"used_percentage": 16.0, "resets_at": 1797160800},
                                            "seven_day": {"used_percentage": 40, "resets_at": 1797440400},
                                            "updated_at": 100})

    def test_same_numbers_do_not_rewrite(self):
        ps.remember_limits(self.status(), now=100)
        ps.remember_limits(self.status(), now=200)
        with open(ps.limits_file()) as f:
            self.assertEqual(json.load(f)["updated_at"], 100)
        ps.remember_limits(self.status(five=17), now=300)
        with open(ps.limits_file()) as f:
            self.assertEqual(json.load(f)["updated_at"], 300)

    def test_no_or_odd_limits_write_nothing(self):
        ps.remember_limits({})
        ps.remember_limits({"rate_limits": {"five_hour": {"used_percentage": "a lot", "resets_at": 5}}})
        self.assertFalse(os.path.exists(ps.limits_file()))


class Proxy(unittest.TestCase):
    NAMES = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "PROMPTSILL_PROXY_LABEL",
             "PROMPTSILL_PROXY_DETAIL", "PROMPTSILL_PROXY_URL", "PROMPTSILL_PROXY_FILE", "TERM_PROGRAM",
             "AGENTMEISTER_METER_PORT")

    def setUp(self):
        reset_opts()
        self.saved = {k: os.environ.pop(k, None) for k in self.NAMES}

    def tearDown(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v

    def test_no_proxy(self):
        self.assertIsNone(ps.proxy_part())

    def test_target_parsing(self):
        os.environ["https_proxy"] = "http://user:pw@corp.example:8080"
        self.assertEqual(ps.proxy_target(), ("corp.example", 8080))
        os.environ["ALL_PROXY"] = "socks5h://[::1]:1080"
        del os.environ["https_proxy"]
        self.assertEqual(ps.proxy_target(), ("::1", 1080))

    def test_agentmeister_traffic_meter_is_not_a_proxy(self):
        meter = "http://127.0.0.1:51751"
        for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
            os.environ[name] = meter
        os.environ["AGENTMEISTER_METER_PORT"] = "51751"
        self.assertIsNone(ps.proxy_target())
        self.assertIsNone(ps.proxy_part())
        # a real proxy next to a stale meter port still counts
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:17892"
        self.assertEqual(ps.proxy_target(), ("127.0.0.1", 17892))

    def test_label_and_remote_proxy(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ\x1b[31m"
        part = ps.proxy_part()
        self.assertEqual(plain(part[1]), "proxy KZ31m")
        self.assertIn(ESC + "[32m", part[1])

    def test_detail_inline_where_links_cannot_be_clicked(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ"
        os.environ["PROMPTSILL_PROXY_DETAIL"] = "vless 203.0.113.7\x1b]8;;x"
        os.environ["PROMPTSILL_PROXY_URL"] = "file:///Users/me/.local/state/mnrh/proxy/exit.html"
        os.environ["TERM_PROGRAM"] = "Apple_Terminal"
        part = ps.proxy_part()
        self.assertEqual(plain(part[1]), "proxy KZ vless 203.0.113.78x")
        self.assertNotIn("]8;;", part[1])
        reset_opts(links=False)
        os.environ["PROMPTSILL_PROXY_DETAIL"] = "vless 203.0.113.7"
        os.environ["TERM_PROGRAM"] = "iTerm.app"
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ vless 203.0.113.7")

    def test_detail_behind_link_where_clickable(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ"
        os.environ["PROMPTSILL_PROXY_DETAIL"] = "vless 203.0.113.7"
        os.environ["PROMPTSILL_PROXY_URL"] = "file:///Users/me/.local/state/mnrh/proxy/exit.html"
        os.environ["TERM_PROGRAM"] = "iTerm.app"
        part = ps.proxy_part()
        self.assertEqual(plain(part[1]), "proxy KZ")
        self.assertIn("]8;;file:///Users/me/.local/state/mnrh/proxy/exit.html", part[1])
        os.environ["PROMPTSILL_PROXY_URL"] = "javascript:alert(1)"
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ vless 203.0.113.7")

    def test_local_proxy_down_and_up(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            os.environ["HTTPS_PROXY"] = f"http://127.0.0.1:{port}"
            os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ"
            real = ps.cached
            ps.cached = lambda name, ttl, fn: fn()
            try:
                self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ")
                srv.close()
                part = ps.proxy_part()
            finally:
                ps.cached = real
        self.assertEqual(plain(part[1]), "proxy KZ down")
        self.assertEqual(part[0], 1)


    def write_state(self, text):
        path = os.path.join(TMP, "proxy-state.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.environ["PROMPTSILL_PROXY_FILE"] = path
        return path

    def test_file_overrides_env(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ"
        os.environ["PROMPTSILL_PROXY_DETAIL"] = "vless 203.0.113.7"
        reset_opts(links=False)
        self.write_state(json.dumps({"label": "test SE", "detail": "hysteria2 198.51.100.4"}))
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy test SE hysteria2 198.51.100.4")
        self.write_state(json.dumps({"label": "test SE", "detail": None}))
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy test SE vless 203.0.113.7")
        self.write_state(json.dumps({"detail": ""}))
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ")

    def test_missing_or_invalid_file_falls_back_to_env(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ"
        for text in ("{not json", "[1, 2]", '"SE"', ""):
            with self.subTest(text=text):
                self.write_state(text)
                self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ")
        os.environ["PROMPTSILL_PROXY_FILE"] = os.path.join(TMP, "no-such-proxy-state.json")
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ")
        os.environ["PROMPTSILL_PROXY_FILE"] = TMP
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ")

    def test_relative_file_is_ignored(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ"
        path = self.write_state(json.dumps({"label": "SE", "closed": True}))
        os.environ["PROMPTSILL_PROXY_FILE"] = os.path.relpath(path)
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy KZ")

    def test_file_values_are_sanitized(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        reset_opts(links=False)
        self.write_state(json.dumps({"label": "SE\x1b[31m" + "x" * 30, "detail": "vless\x1b]8;;x 198.51.100.4" + "y" * 40}))
        part = ps.proxy_part()
        self.assertEqual(plain(part[1]), "proxy SE31m" + "x" * 15 + " vless8x 198.51.100.4" + "y" * 20)
        self.assertNotIn("]8;;", part[1])

    def test_closed(self):
        os.environ["HTTPS_PROXY"] = "http://corp.example:8080"
        os.environ["PROMPTSILL_PROXY_LABEL"] = "KZ"
        self.write_state(json.dumps({"label": "test", "closed": True}))
        part = ps.proxy_part()
        self.assertEqual(plain(part[1]), "proxy test closed")
        self.assertIn(ESC + "[31m", part[1])
        self.assertEqual(part[0], 1)
        reset_opts(lang="ru")
        self.assertEqual(plain(ps.proxy_part()[1]), "прокси test закрыт")
        reset_opts()
        self.write_state(json.dumps({"label": "test", "closed": "yes"}))
        self.assertEqual(plain(ps.proxy_part()[1]), "proxy test")


class OtherSessions(unittest.TestCase):
    now = 1_800_000_000

    def setUp(self):
        reset_opts()

    def s(self, sid, status, ago, name=None, started_ago=3600):
        return {"sessionId": sid, "status": status, "name": name or sid, "cwd": "/w/" + sid,
                "statusUpdatedAt": (self.now - ago) * 1000, "startedAt": (self.now - started_ago) * 1000}

    def texts(self, sessions):
        return [plain(p[1]) for p in ps.others_parts({"session_id": "me"}, sessions, self.now)]

    def test_waiting_and_done(self):
        sessions = [self.s("me", "waiting", 5), self.s("kcalm", "waiting", 30), self.s("auth", "idle", 60),
                    self.s("old", "idle", 3600), self.s("busy", "busy", 10)]
        self.assertEqual(self.texts(sessions), ["kcalm waits for you", "auth done"])
        reset_opts(lang="ru")
        self.assertEqual(self.texts(sessions), ["kcalm ждет тебя", "auth закончила"])

    def test_day_old_waiting_entry_is_a_leftover(self):
        self.assertEqual(self.texts([self.s("crashed", "waiting", 2 * 86400), self.s("kcalm", "waiting", 3600)]),
                         ["kcalm waits for you"])

    def test_fresh_idle_session_is_not_done(self):
        self.assertEqual(self.texts([self.s("new", "idle", 60, started_ago=61)]), [])

    def test_many_are_counted(self):
        sessions = [self.s(n, "waiting", 10) for n in ("a", "b", "c")] + [self.s(n, "idle", 10) for n in ("d", "e")]
        self.assertEqual(self.texts(sessions), ["3 sessions wait for you", "d, e done"])

    def test_name_falls_back_to_folder(self):
        s = self.s("x", "waiting", 10)
        s["name"] = None
        self.assertEqual(self.texts([s]), ["x waits for you"])


class Disk(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def test_only_when_low(self):
        self.assertIsNone(ps.disk_part(100 * ps.GB))
        self.assertIsNone(ps.disk_part(None))
        part = ps.disk_part(12 * ps.GB)
        self.assertEqual(plain(part[1]), "disk 12.0 GB free")
        self.assertIn(ESC + "[33m", part[1])
        self.assertIn(ESC + "[31m", ps.disk_part(3 * ps.GB)[1])

    def test_reads_home(self):
        self.assertGreater(ps.disk_free(), 0)


class GitState(unittest.TestCase):
    def setUp(self):
        reset_opts()
        self.git_dir = tempfile.mkdtemp(dir=TMP)

    def write(self, *path, text=""):
        full = os.path.join(self.git_dir, *path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)

    def test_nothing_in_progress(self):
        self.assertIsNone(ps.git_op(self.git_dir))
        self.assertIsNone(ps.git_op(None))
        self.assertIsNone(ps.op_part(None, {"conflicts": 0}))

    def test_rebase_with_conflicts(self):
        self.write("rebase-merge", "head-name", text="refs/heads/feat\n")
        self.write("rebase-merge", "msgnum", text="3\n")
        self.write("rebase-merge", "end", text="7\n")
        op = ps.git_op(self.git_dir)
        self.assertEqual(op, {"op": "rebase", "branch": "feat", "step": "3/7"})
        g = {"branch": "(detached)", "ahead": 0, "behind": 0, "upstream": False, "changed": 2, "conflicts": 2}
        self.assertEqual(plain(ps.op_part(op, g)[1]), "rebasing 3/7, conflicts 2")
        self.assertIn(ESC + "[31m", ps.op_part(op, g)[1])
        self.assertTrue(plain(ps.branch_part(g, {"repo": None}, {}, op)[1]).startswith("feat ±2"))

    def test_merge(self):
        self.write("MERGE_HEAD", text="abc\n")
        op = ps.git_op(self.git_dir)
        self.assertEqual(plain(ps.op_part(op, {"conflicts": 0})[1]), "merging")
        reset_opts(lang="ru")
        self.assertEqual(plain(ps.op_part(op, {"conflicts": 1})[1]), "слияние, конфликты 1")

    def test_conflict_lines_counted(self):
        out = "# branch.head main\n1 .M N... 100644 100644 100644 a b f\nu UU N... 100644 100644 100644 100644 a b c g\n"
        real = ps.run
        ps.run = lambda cmd, **kw: out
        try:
            g = ps.git("/x")
        finally:
            ps.run = real
        self.assertEqual((g["changed"], g["conflicts"]), (2, 1))


class Repo(unittest.TestCase):
    def test_project_and_status_in_a_real_repo(self):
        repo = tempfile.mkdtemp(dir=TMP)
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        sub = os.path.join(repo, "sub")
        os.makedirs(sub)
        with open(os.path.join(sub, "f"), "w") as f:
            f.write("x")
        proj = ps.project(sub)
        self.assertEqual(os.path.realpath(proj["root"]), os.path.realpath(repo))
        self.assertEqual(os.path.realpath(proj["git_dir"]), os.path.realpath(os.path.join(repo, ".git")))
        g = ps.git(sub)
        self.assertEqual((g["branch"], g["changed"]), ("main", 1))
        self.assertFalse(os.path.exists(os.path.join(repo, ".git", "index.lock")))

    def test_outside_a_repo(self):
        folder = tempfile.mkdtemp(dir=TMP)
        proj = ps.project(folder)
        self.assertEqual((proj["root"], proj["git_dir"]), (folder, None))


class Power(unittest.TestCase):
    def setUp(self):
        reset_opts()

    def fake(self, outputs):
        real_run, real_platform = ps.run, ps.sys.platform
        ps.run = lambda cmd, **kw: outputs.get(" ".join(cmd[1:]), "")
        ps.sys.platform = "darwin"
        try:
            return ps.power()
        finally:
            ps.run, ps.sys.platform = real_run, real_platform

    def test_calm_mac(self):
        p = self.fake({"-g": " lowpowermode         0\n",
                       "-g therm": "Note: No thermal warning level has been recorded\n",
                       "-g batt": "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged; 0:00 remaining\n"})
        self.assertEqual(p, {"low_power": False})
        self.assertEqual(ps.power_parts(p), [])

    def test_hot_slow_and_draining(self):
        p = self.fake({"-g": " lowpowermode         1\n",
                       "-g therm": "Thermal warning level set to 2.\n\tCPU_Speed_Limit \t= 70\n",
                       "-g batt": " -InternalBattery-0 (id=1)\t9%; discharging; 0:20 remaining\n"})
        self.assertEqual(p, {"low_power": True, "cpu_limit": 70, "hot": True, "battery": 9})
        texts = [plain(x[1]) for x in ps.power_parts(p)]
        self.assertEqual(texts, ["CPU slowed to 70%", "low power mode", "battery 9%"])
        self.assertIn(ESC + "[31m", ps.power_parts(p)[2][1])
        self.assertEqual([plain(x[1]) for x in ps.power_parts({"hot": True})], ["overheating"])

    def test_off_macos(self):
        real = ps.sys.platform
        ps.sys.platform = "linux"
        try:
            self.assertEqual(ps.power(), {})
        finally:
            ps.sys.platform = real


class Platform(unittest.TestCase):
    def test_memory_skipped_off_macos(self):
        real = ps.sys.platform
        ps.sys.platform = "linux"
        try:
            self.assertEqual(ps.memory(), {})
        finally:
            ps.sys.platform = real


def cli(*args, stdin=None, env=None):
    full = dict(os.environ, **(env or {}))
    return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, capture_output=True, text=True, env=full)


class Install(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        self.settings = os.path.join(self.dir, "settings.json")
        self.env = {"XDG_CONFIG_HOME": os.path.join(self.dir, "config")}

    def read(self):
        with open(self.settings) as f:
            return json.load(f)

    def write(self, data):
        with open(self.settings, "w") as f:
            json.dump(data, f)

    def run_cli(self, *args):
        return cli(*args, "--settings", self.settings, env=self.env)

    def test_fresh_install_and_uninstall(self):
        r = self.run_cli("install")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = self.read()["statusLine"]
        self.assertIn("promptsill", line["command"])
        self.assertEqual(line["refreshInterval"], 10)
        self.assertIs(line["hideVimModeIndicator"], True)
        r = self.run_cli("uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("statusLine", self.read())

    def test_keeps_other_settings_and_backs_up(self):
        self.write({"model": "opus", "hooks": {"Stop": []}})
        self.assertEqual(self.run_cli("install").returncode, 0)
        data = self.read()
        self.assertEqual(data["model"], "opus")
        self.assertEqual(data["hooks"], {"Stop": []})
        with open(self.settings + ".promptsill-backup") as f:
            self.assertEqual(json.load(f), {"model": "opus", "hooks": {"Stop": []}})

    def test_foreign_statusline_needs_force_and_comes_back(self):
        foreign = {"type": "command", "command": "~/bin/my-line.sh", "padding": 1}
        self.write({"statusLine": foreign})
        r = self.run_cli("install")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.read()["statusLine"], foreign)
        self.assertEqual(self.run_cli("install", "--force").returncode, 0)
        self.assertIn("promptsill", self.read()["statusLine"]["command"])
        self.assertEqual(self.run_cli("uninstall").returncode, 0)
        self.assertEqual(self.read()["statusLine"], foreign)

    def test_reinstall_updates_own_entry(self):
        self.write({"statusLine": {"type": "command", "command": "/old/promptsill", "refreshInterval": 30}})
        self.assertEqual(self.run_cli("install", "--lang", "ru").returncode, 0)
        line = self.read()["statusLine"]
        self.assertTrue(line["command"].endswith("--lang ru"))
        self.assertEqual(line["refreshInterval"], 30)

    def test_broken_json_is_left_alone(self):
        with open(self.settings, "w") as f:
            f.write("{not json")
        r = self.run_cli("install")
        self.assertEqual(r.returncode, 1)
        with open(self.settings) as f:
            self.assertEqual(f.read(), "{not json")

    def test_uninstall_leaves_foreign_line(self):
        self.write({"statusLine": {"type": "command", "command": "other"}})
        self.assertEqual(self.run_cli("uninstall").returncode, 0)
        self.assertEqual(self.read()["statusLine"]["command"], "other")

    def test_subagent_line_installed_and_removed(self):
        self.assertEqual(self.run_cli("install").returncode, 0)
        sub = self.read()["subagentStatusLine"]
        self.assertTrue(sub["command"].endswith(" subagents"), sub)
        self.assertEqual(self.run_cli("uninstall").returncode, 0)
        self.assertNotIn("subagentStatusLine", self.read())

    def test_foreign_subagent_line_is_kept(self):
        mine = {"type": "command", "command": "~/bin/agents.sh"}
        self.write({"subagentStatusLine": mine})
        self.assertEqual(self.run_cli("install").returncode, 0)
        self.assertEqual(self.read()["subagentStatusLine"], mine)
        self.run_cli("uninstall")
        self.assertEqual(self.read()["subagentStatusLine"], mine)

    def test_symlinked_settings_stay_a_symlink(self):
        target = os.path.join(self.dir, "dotfiles-settings.json")
        with open(target, "w") as f:
            json.dump({"theme": "dark"}, f)
        os.symlink(target, self.settings)
        self.assertEqual(self.run_cli("install").returncode, 0)
        self.assertTrue(os.path.islink(self.settings))
        with open(target) as f:
            self.assertIn("promptsill", json.load(f)["statusLine"]["command"])

    def test_only_a_promptsill_program_counts_as_ours(self):
        self.assertTrue(ps.ours({"command": "/opt/homebrew/bin/promptsill"}))
        self.assertTrue(ps.ours({"command": "'/a b/promptsill' --lang ru"}))
        self.assertTrue(ps.ours({"command": "python3 ~/src/promptsill/promptsill"}))
        self.assertFalse(ps.ours({"command": "~/bin/promptsill-wrap.sh && other"}))
        self.assertFalse(ps.ours({"command": "echo 'it is not promptsill"}))
        self.assertFalse(ps.ours("promptsill"))

    def test_plugin_data_copy_and_sync(self):
        data = os.path.join(self.dir, "plugin-data")
        self.assertEqual(self.run_cli("install", "--plugin-data", data).returncode, 0)
        copy = os.path.join(data, "promptsill")
        self.assertTrue(os.access(copy, os.X_OK))
        self.assertEqual(self.read()["statusLine"]["command"], copy)
        with open(copy, "a") as f:
            f.write("\n# stale\n")
        self.assertEqual(cli("_sync", data).returncode, 0)
        with open(copy) as a, open(SCRIPT) as b:
            self.assertEqual(a.read(), b.read())


class Badges(unittest.TestCase):
    def setUp(self):
        reset_opts()
        shutil.rmtree(ps.BADGES, ignore_errors=True)
        os.makedirs(ps.BADGES)

    def put(self, name, **data):
        with open(os.path.join(ps.BADGES, name + ".json"), "w") as f:
            json.dump(data, f)

    def texts(self, d=None, cwd="/work/app"):
        return [plain(p[1]) for p in ps.badges(d or {"session_id": "s1"}, cwd)]

    def test_shows_text_with_color(self):
        self.put("mode", text="humanize", color="green")
        parts = ps.badges({}, "/work")
        self.assertEqual(plain(parts[0][1]), "humanize")
        self.assertIn(ESC + "[32m", parts[0][1])

    def test_filters_session_folder_and_expiry(self):
        self.put("a", text="mine", session="s1")
        self.put("b", text="other session", session="s2")
        self.put("c", text="here", cwd="/work")
        self.put("d", text="elsewhere", cwd="/other")
        self.put("e", text="old", expires=time.time() - 1)
        self.put("f", text="fresh", expires=time.time() + 60)
        self.assertEqual(self.texts(), ["mine", "here", "fresh"])

    def test_bad_files_are_skipped(self):
        self.put("empty", text="")
        self.put("weird", text="a\x1b[31mb", priority="high", color="purple")
        with open(os.path.join(ps.BADGES, "broken.json"), "w") as f:
            f.write("{")
        self.assertEqual(self.texts(), ["a[31mb"])

    def test_no_folder(self):
        shutil.rmtree(ps.BADGES)
        self.assertEqual(ps.badges({}, "/"), [])

    def test_cli_set_list_clear(self):
        env = {"XDG_STATE_HOME": os.environ["XDG_STATE_HOME"]}
        self.assertEqual(cli("badge", "set", "mnrh-x", "hello", "world", "--color", "cyan", "--ttl", "60",
                             env=env).returncode, 0)
        with open(os.path.join(ps.BADGES, "mnrh-x.json")) as f:
            data = json.load(f)
        self.assertEqual(data["text"], "hello world")
        self.assertEqual(data["color"], "cyan")
        self.assertIn("mnrh-x", cli("badge", "list", env=env).stdout)
        self.assertEqual(cli("badge", "set", "bad/name", "x", env=env).returncode, 2)
        self.assertEqual(cli("badge", "set", "x", "y", "--color", "pink", env=env).returncode, 2)
        self.assertEqual(cli("badge", "clear", "mnrh-x", env=env).returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(ps.BADGES, "mnrh-x.json")))


class Cli(unittest.TestCase):
    def test_stdin_json(self):
        d = {"workspace": {"current_dir": TMP}, "context_window": {"used_percentage": 5}}
        r = cli(stdin=json.dumps(d), env={"COLUMNS": "20", "LC_ALL": "en_US.UTF-8"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("context", r.stdout)

    def test_undecodable_process_output(self):
        self.assertEqual(ps.run(["printf", "a\\377b"]), "a\ufffdb")

    def test_ascii_stdout(self):
        env = dict(os.environ, PYTHONIOENCODING="ascii")
        r = cli("preview", "--width", "200", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_garbage_stdin(self):
        self.assertEqual(cli(stdin="junk").returncode, 0)

    def test_preview_and_version(self):
        self.assertEqual(cli("preview", "--lang", "ru", "--width", "200").returncode, 0)
        self.assertEqual(cli("--version").stdout.strip(), ps.VERSION)
        self.assertEqual(cli("bogus").returncode, 2)


if __name__ == "__main__":
    unittest.main()
