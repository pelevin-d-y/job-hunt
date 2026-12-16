import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

import jobhunt
from src import ai, buttons, collect, config, feeds, letter, score, setup_tools, tg, track


class ConfigAndSetupTest(unittest.TestCase):
    def test_load_env_respects_existing_and_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                '# comment\n'
                'export AI_PROVIDER="openai"\n'
                "AI_MODEL='gpt-4o-mini'\n"
                "TELEGRAM_CHAT_ID=12345\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"AI_PROVIDER": "claude"}, clear=True):
                config.load_env(env_file)
                self.assertEqual(os.environ["AI_PROVIDER"], "claude")
                self.assertEqual(os.environ["AI_MODEL"], "gpt-4o-mini")
                self.assertEqual(os.environ["TELEGRAM_CHAT_ID"], "12345")

    def test_init_and_doctor_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp) / "config"
            ddir = Path(tmp) / "data"
            env_file = Path(tmp) / ".env"
            with patch.dict(
                os.environ,
                {
                    "JOBHUNT_CONFIG_DIR": str(cdir),
                    "JOBHUNT_DATA_DIR": str(ddir),
                    "JOBHUNT_ENV_FILE": str(env_file),
                    "AI_PROVIDER": "openai",
                    "OPENAI_API_KEY": "sk-test",
                },
                clear=True,
            ), redirect_stdout(io.StringIO()) as out:
                setup_tools.init_project()
                self.assertTrue((cdir / "config.toml").exists())
                self.assertTrue((cdir / "resume.md").exists())
                self.assertTrue((cdir / "profile.md").exists())
                self.assertTrue(env_file.exists())
                code = setup_tools.doctor(offline=True)
                self.assertEqual(code, 0, out.getvalue())

    def test_custom_roles_override_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp) / "config"
            cdir.mkdir()
            (cdir / "config.toml").write_text(
                '[digest.roles.BE]\nlabel = "Backend"\nquota = 10\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JOBHUNT_CONFIG_DIR": str(cdir)}):
                cfg = config.load_config()
            self.assertEqual(list(cfg["digest"]["roles"].keys()), ["BE"])

    def test_all_presets_init_doctor_and_filters(self):
        expectations = {
            "frontend": ("Senior Frontend Engineer", "Software Engineer, Python", "FE"),
            "backend": ("Senior Go Backend Engineer", "Senior Frontend Developer", "BE"),
            "devops": ("Senior SRE / Kubernetes Engineer", "Frontend Developer", "DEVOPS"),
            "qa": ("Senior QA Automation Engineer (Playwright)", "Junior Game Tester", "AQA"),
        }
        self.assertEqual(set(expectations), set(setup_tools.PRESETS))
        for preset, (good_title, bad_title, expected_role) in expectations.items():
            with tempfile.TemporaryDirectory() as tmp:
                cdir = Path(tmp) / "config"
                ddir = Path(tmp) / "data"
                env_file = Path(tmp) / ".env"
                with patch.dict(
                    os.environ,
                    {
                        "JOBHUNT_CONFIG_DIR": str(cdir),
                        "JOBHUNT_DATA_DIR": str(ddir),
                        "JOBHUNT_ENV_FILE": str(env_file),
                        "AI_PROVIDER": "openai",
                        "OPENAI_API_KEY": "sk-test",
                    },
                    clear=True,
                ), redirect_stdout(io.StringIO()) as out:
                    rc = jobhunt.main(["init", "--preset", preset])
                    self.assertEqual(rc, 0)
                    self.assertEqual(setup_tools.doctor(offline=True), 0, out.getvalue())
                    cfg = config.load_config()
                    self.assertIn(expected_role, cfg["digest"]["roles"])
                    flt = collect.Filters(cfg)
                    self.assertTrue(flt.title_ok(good_title), (preset, good_title))
                    self.assertFalse(flt.title_ok(bad_title), (preset, bad_title))
                    self.assertTrue(score.build_prompt(cfg))


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load_example_config()
        self.flt = collect.Filters(self.cfg)

    def test_titles(self):
        for title in [
            "Senior UI Developer",
            "Senior UI Engineer, Platform",
            "Фронтэнд-разработчик",
            "Ведущий разработчик интерфейсов",
            "Senior Frontend Engineer, Sales Dashboard",
            "Senior Frontend Engineer, Test Infrastructure",
        ]:
            self.assertTrue(self.flt.title_ok(title), title)
        for title in [
            "Junior React Developer",
            "Frontend QA Engineer",
            "Principal Software Engineer",
            "React Native Developer",
            "Software Engineer, Python",
            "Test Engineer, React",
        ]:
            self.assertFalse(self.flt.title_ok(title), title)

    def test_location_remote_only(self):
        for loc, desc, expected in [
            ("Tbilisi", "On-site only", "no"),
            ("Remote", "Work from anywhere in the UK", "no"),
            ("Remote", "Work from anywhere in the world", "yes"),
            ("Remote", "Remote worldwide. Must be based in Germany. UTC+1 to UTC+4", "no"),
            ("Remote", "Remote (Global)", "yes"),
            ("Remote", "6+ hours overlap with CET", "unclear"),
            ("Remote", "UTC-3 to UTC+3", "unclear"),
            ("Remote", "UTC-6 to UTC+2", "no"),
            ("Georgia, USA", "Remote", "no"),
            ("Remote - Tbilisi", "React", "yes"),
        ]:
            actual, reason = self.flt.remote_verdict(dict(source="ashby", location=loc, desc=desc))
            self.assertEqual(actual, expected, (loc, desc, reason))

    def test_location_allows_onsite_when_remote_only_false(self):
        cfg = config.load_example_config()
        cfg["geo"]["remote_only"] = False
        flt = collect.Filters(cfg)
        verdict, _ = flt.remote_verdict(dict(source="ashby", location="Москва", desc="Офис"))
        self.assertEqual(verdict, "yes")

    def test_ru_description(self):
        body = (
            '"archived":false<div class="vacancy-description__text"><div>React<br>TS</div>'
            "<p>API</p></div><div>Похожие вакансии Java</div>"
        )
        j = dict(url="stub", source="habr")
        with patch.object(collect, "http_status", return_value=(200, body, "stub")):
            collect.ru_page(j)
        self.assertEqual(j["desc"], "React\nTS\nAPI")

    def test_hh_partial_failure(self):
        rss = b"<rss><item><title>React</title><link>https://hh.ru/vacancy/1</link></item></rss>"
        with patch.object(collect, "get", side_effect=[rss, OSError(), OSError()]), patch.object(
            feeds, "hh_search", side_effect=[[{"key": "hh:2"}], ValueError("CAPTCHA")]
        ):
            jobs, errors = collect.hh(["one", "two", "three"])
        self.assertEqual([j["key"] for j in jobs], ["hh:1", "hh:2"])
        self.assertIn("CAPTCHA", errors[0])

    def test_hh_queue_checks_liveness_and_seen(self):
        def visit(j):
            j["_ru_alive"] = (True, "ok")
            j["desc"] = "fresh"
            return True

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), patch.dict(
            os.environ, {"JOBHUNT_DATA_DIR": tmp}
        ), patch.object(collect.time, "sleep"), patch.object(collect, "ru_page", side_effect=visit) as check:
            ddir = Path(tmp)
            row = dict(
                source="hh",
                company="Test",
                title="React",
                location="Москва",
                remote=True,
                posted=date.today().isoformat(),
                desc="old",
                url="https://hh.ru/vacancy/1",
            )
            (ddir / "queue.json").write_text(json.dumps([row | {"key": "hh:1"}, row | {"key": "hh:2"}]))
            (ddir / "seen.json").write_text('{"hh:2":"2026-12-12"}')
            collect.process([], True, cfg=self.cfg)
            check.assert_called_once()
            (j,) = json.loads((ddir / "jobs_new.json").read_text())
            self.assertEqual((j["key"], j["desc"]), ("hh:1", "fresh"))

    def test_public_telegram_feed(self):
        body = (
            '<div data-post="job_react/123"><div class="js-message_text">#удаленка<br>'
            'Example<br>Senior Frontend Developer<br>React</div><time datetime="2026-12-12"></time></div>'
        )
        with patch.object(feeds, "page", return_value=body):
            (j,) = feeds.telegram("job_react")
        self.assertEqual((j["company"], j["title"], j["posted"]), ("Example", "Senior Frontend Developer", "2026-12-12"))


class DigestAndAiTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load_example_config()
        self.j = dict(
            company="A & B",
            title="Frontend",
            key="a:1",
            source="a",
            url="https://test.invalid/a?x&y",
            posted="2026-12-12",
            salary="",
            remote_evidence="remote",
            remote_verdict="yes",
            alive_check="ok",
        )
        self.r = dict(score=9, role="FE", level="senior", lang="RU", geo="yes", fit="React <TS>", risks="", apply="")

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "secret"}, clear=True)
    @patch.object(score, "build_prompt", return_value="Test profile\n")
    def test_cli_and_api_providers(self, _prompt):
        with patch.object(ai.subprocess, "run") as run:
            run.return_value.stdout = '{"0":null}'
            self.assertEqual(score.score_jobs([self.j], self.cfg), [])
            self.assertEqual(run.call_args.args[0][:4], ["claude", "-p", "--model", "sonnet"])
            self.assertNotIn("TELEGRAM_BOT_TOKEN", run.call_args.kwargs["env"])

            os.environ.update(AI_PROVIDER="antigravity", AI_MODEL="test-model")
            result = dict(status="SUCCESS", response=json.dumps({"0": self.r}))
            run.return_value.stdout = '{"event":"init"}\n' + json.dumps(dict(event="result", result=result))
            (row,) = score.score_jobs([self.j], self.cfg)
            self.assertEqual(row["group"], "today")
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[:3], ["agy", "--model", "test-model"])
            self.assertIn("command(*)", json.loads(cmd[cmd.index("--settings") + 1])["permissions"]["deny"])
            message = json.loads(run.call_args.kwargs["input"])["message"]["content"]
            self.assertIn(self.j["title"], message)
            self.assertNotIn(self.j["url"], message)

            os.environ.update(AI_PROVIDER="codex", AI_MODEL="")
            run.return_value.stdout = json.dumps({"0": self.r})
            (row,) = score.score_jobs([self.j], self.cfg)
            self.assertEqual(row["score"], 9)
            codex_cmd = run.call_args.args[0]
            self.assertEqual(codex_cmd[:2], ["codex", "exec"])
            self.assertIn("--skip-git-repo-check", codex_cmd)
            self.assertIn("--ephemeral", codex_cmd)
            self.assertNotIn("--model", codex_cmd)

        os.environ.update(AI_PROVIDER="openai", AI_MODEL="gpt-test", OPENAI_API_KEY="sk-1")
        with patch.object(ai, "_http_post_json", return_value={"choices": [{"message": {"content": json.dumps({"0": self.r})}}]}) as post:
            (row,) = score.score_jobs([self.j], self.cfg)
            self.assertEqual(row["score"], 9)
            self.assertEqual(post.call_args.args[2]["model"], "gpt-test")

        os.environ.update(AI_PROVIDER="anthropic", AI_MODEL="claude-test", ANTHROPIC_API_KEY="sk-ant")
        with patch.object(ai, "_http_post_json", return_value={"content": [{"type": "text", "text": json.dumps({"0": self.r})}]}) as post:
            (row,) = score.score_jobs([self.j], self.cfg)
            self.assertEqual(row["score"], 9)
            self.assertEqual(post.call_args.args[2]["model"], "claude-test")

    def test_untrusted_scores_and_html_escape(self):
        with self.assertRaises(ValueError):
            score.parse("{}", [self.j], self.cfg)
        with self.assertRaises(ValueError):
            score.parse(json.dumps({"0": self.r | {"score": 11}}), [self.j], self.cfg)
        fenced = "```json\n" + json.dumps({"0": self.r | {"url": "https://evil.invalid"}}) + "\n```"
        (row,) = score.parse(fenced, [self.j | {"remote_verdict": "unclear"}], self.cfg)
        self.assertEqual(row["group"], "geo")
        self.assertEqual(row["url"], self.j["url"])
        report = dict(stats=dict(total=1, title_rejected=0, new=0, unclear_remote=1), failed={"hh": "403"})
        text = score.render([row], 0, report, self.cfg)
        self.assertIn("A &amp; B", text)
        self.assertIn("React &lt;TS&gt;", text)
        self.assertIn("test.invalid/a?x&amp;y", text)
        self.assertIn("Уточнить географию", text)
        self.assertIn("hh", text)

    def test_soft_role_targets_and_limits(self):
        rows = [
            self.j | self.r | dict(company=f"{role} {i}", role=role, group="today")
            for role in ("FE", "FS", "OTHER")
            for i in range(16)
        ]
        chosen, rest = score.select(rows, self.cfg)
        self.assertEqual(rest, 33)
        self.assertEqual([sum(j["role"] == r for j in chosen) for r in ("FE", "FS", "OTHER")], [9, 5, 1])

    def test_prefer_confirmed_duplicate(self):
        j = self.j | self.r
        chosen, rest = score.select([j | {"group": "geo"}, j | {"group": "later", "score": 7}], self.cfg)
        self.assertEqual((chosen[0]["group"], len(chosen), rest), ("later", 1, 0))

    def test_mark_and_track(self):
        rows = [self.j | self.r | dict(company=str(i), id=str(i), key=f"a:{i}", group="today") for i in range(22)]
        rows[-1]["group"] = "geo"
        rows[-2]["group"] = "practice"
        chosen, rest = score.select(rows, self.cfg)
        self.assertEqual((len(chosen), rest), (15, 7))
        self.assertEqual(sum(j["group"] == "today" for j in chosen), 7)
        self.assertEqual(set(j["group"] for j in chosen), set(score.GROUPS))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"JOBHUNT_DATA_DIR": tmp}), redirect_stdout(
            io.StringIO()
        ) as output:
            (Path(tmp) / "selected.json").write_text(json.dumps(chosen))
            collect.mark_seen()
            self.assertEqual(set(json.loads((Path(tmp) / "seen.json").read_text())), {j["key"] for j in chosen})
            for status in ["отклик", "отклик", "интервью", "отказ"]:
                track.record(chosen[0]["id"], status, "")
            track.summary(track.events(), 30, self.cfg)
            self.assertIn("отклики 1 · интервью 1 (100%)", output.getvalue())
            self.assertIn(date.today().isoformat(), output.getvalue())


class TelegramButtonsAndLetterTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.ddir = Path(self.folder.name) / "data"
        self.cdir = Path(self.folder.name) / "config"
        self.ddir.mkdir()
        self.cdir.mkdir()
        (self.ddir / "archive").mkdir()
        (self.cdir / "resume.md").write_text("FACTS", encoding="utf-8")
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "JOBHUNT_DATA_DIR": str(self.ddir),
                    "JOBHUNT_CONFIG_DIR": str(self.cdir),
                    "TELEGRAM_BOT_TOKEN": "tok",
                    "TELEGRAM_CHAT_ID": "42",
                },
            )
        )
        self.stamp = "2026-12-13T09-00-00.000Z"
        jobs = [
            dict(
                id=str(n),
                role="FE",
                level="senior",
                company=f"Company {n}",
                title="Developer",
                source="hh",
                url=f"https://example.org/{n}",
            )
            for n in range(15)
        ]
        (self.ddir / "archive" / f"{self.stamp}.json").write_text(json.dumps(jobs))
        (self.ddir / "selected.json").write_text("[]")

    def test_archive_navigation_and_changes(self):
        rows = buttons.menu(self.stamp + ":0:list")["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(rows), 6)
        page = buttons.menu(rows[-1][2]["callback_data"])["reply_markup"]["inline_keyboard"]
        actions = buttons.menu(page[2][0]["callback_data"])["reply_markup"]["inline_keyboard"]
        self.assertEqual(actions[0][0]["url"], "https://example.org/12")
        self.assertFalse(track.log_path().exists())
        for row in actions[1:]:
            for btn in row:
                self.assertLessEqual(len(btn["callback_data"].encode()), 64)
        for code in ["save", "apply", "apply", "meet", "offer", "no"]:
            result = buttons.menu(f"{self.stamp}:12:{code}")
            self.assertIn("✓", result["reply_markup"]["inline_keyboard"][2][0]["text"])
        evts = track.events()
        self.assertEqual([e["status"] for e in evts], ["интерес", "отклик", "интервью", "оффер", "отказ"])

    def test_skip_needs_reason_and_can_go_back(self):
        rows = buttons.menu(self.stamp + ":1:skip")["reply_markup"]["inline_keyboard"]
        buttons.menu(rows[-1][0]["callback_data"])
        self.assertFalse(track.log_path().exists())
        buttons.menu(rows[1][0]["callback_data"])
        (event,) = track.events()
        self.assertEqual((event["id"], event["status"], event["reason"]), ("1", "пропуск", "Зарплата"))

    def test_cover_letter(self):
        letter_row = buttons.menu(self.stamp + ":3:open")["reply_markup"]["inline_keyboard"][-2]
        self.assertEqual(
            [b["callback_data"] for b in letter_row],
            [self.stamp + ":3:lshort", self.stamp + ":3:letter", self.stamp + ":3:llong"],
        )
        btn = letter_row[1]["callback_data"]
        with self.assertRaises(SystemExit):
            letter.draft(letter.find(btn))
        jobs = json.loads((self.ddir / "archive" / f"{self.stamp}.json").read_text())
        jobs[3]["desc"] = "Build React tables"
        (self.ddir / "archive" / f"{self.stamp}.json").write_text(json.dumps(jobs))
        with patch.object(ai, "ask", return_value=" Dear team \n") as ask_mock:
            self.assertEqual(letter.draft(letter.find(btn)), "Dear team")
            self.assertEqual(letter.find("3"), jobs[3])
            _, _, normal_prompt = ask_mock.call_args.args
            self.assertIn("500–900 символов", normal_prompt)
            self.assertIn("FACTS", normal_prompt)
            self.assertIn("Build React tables", normal_prompt)
            self.assertNotIn("example.org", normal_prompt)

            letter.draft(letter.find(letter_row[0]["callback_data"]), size="short")
            self.assertIn("200–400 символов", ask_mock.call_args.args[2])

            letter.draft(letter.find(letter_row[2]["callback_data"]), size="long")
            self.assertIn("1000–1400 символов", ask_mock.call_args.args[2])

    def test_tg_send_fallback_and_button_press(self):
        calls = []

        def fake_api(method, body=None, **kwargs):
            calls.append((method, body))
            if method == "sendMessage" and body.get("parse_mode") == "HTML":
                raise RuntimeError("Bad Request: can't parse entities")
            return {}

        with patch.object(tg, "api", side_effect=fake_api), redirect_stdout(io.StringIO()):
            tg.send_text("<b>Broken", html_mode=True)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("parse_mode", calls[1][1])

        calls.clear()
        query = {
            "id": "cb1",
            "from": {"id": 42},
            "message": {"message_id": 99, "chat": {"id": 42, "type": "private"}},
            "data": f"{self.stamp}:0:save",
        }
        with patch.object(tg, "api", side_effect=fake_api), redirect_stdout(io.StringIO()):
            tg.handle_press(query)
        self.assertIn("editMessageReplyMarkup", [c[0] for c in calls])
        self.assertEqual(track.events()[0]["status"], "интерес")

        # При 'message is not modified' (залипший UI клиента) клавиатура принудительно перерисовывается
        edit_calls = []

        def not_modified_api(method, body=None, **kwargs):
            if method == "editMessageReplyMarkup":
                edit_calls.append(body)
                if len(edit_calls) == 1:
                    raise RuntimeError("Bad Request: message is not modified")
            return {}

        with patch.object(tg, "api", side_effect=not_modified_api), redirect_stdout(io.StringIO()):
            tg.handle_press(query | {"data": f"{self.stamp}:0:list"})
        self.assertEqual(len(edit_calls), 3)
        self.assertEqual(edit_calls[1]["reply_markup"], {"inline_keyboard": []})

    def test_reject_bad_callback(self):
        for data in ["../../file:0:apply", self.stamp + ":99:apply", self.stamp + ":2:garbage"]:
            with self.assertRaises((ValueError, IndexError, KeyError)):
                buttons.menu(data)
        self.assertFalse(track.log_path().exists())

    def test_cli_schedule_cron(self):
        with redirect_stdout(io.StringIO()) as out:
            rc = jobhunt.main(["schedule", "--format", "cron", "--hour", "9", "--minute", "30"])
        self.assertEqual(rc, 0)
        self.assertIn("30 9 * * *", out.getvalue())


if __name__ == "__main__":
    unittest.main()
