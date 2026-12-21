#!/usr/bin/env python3
"""Unit and integration tests for notes.py.

Uses real temporary directories and real temporary git repositories, with no mocks.
Always sets AGENT_BRIDGES_HOME and HOME to isolated temporary directories.
Secret-shaped fixtures are constructed at runtime via string concatenation.
"""

import datetime
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
NOTES_PY = os.path.join(SCRIPT_DIR, "notes.py")
sys.path.insert(0, SCRIPT_DIR)
import notes  # noqa: E402


def _make_luhn(prefix: str, total_len: int) -> str:
    """Build a Luhn-valid digit string of total_len starting with prefix."""
    body = prefix + ("1" * (total_len - len(prefix) - 1))
    # Compute check digit
    total = 0
    for idx, ch in enumerate(body[::-1]):
        d = int(ch)
        if idx % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    check = (10 - (total % 10)) % 10
    return body + str(check)


class NotesTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._tmp.name)
        self.fake_home = os.path.join(self.root, "home")
        self.ab_home = os.path.join(self.root, "ab_home")
        os.makedirs(self.fake_home, mode=0o700)

        self.env = os.environ.copy()
        self.env["HOME"] = self.fake_home
        self.env["AGENT_BRIDGES_HOME"] = self.ab_home
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.env["GIT_AUTHOR_NAME"] = "Test User"
        self.env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        self.env["GIT_COMMITTER_NAME"] = "Test User"
        self.env["GIT_COMMITTER_EMAIL"] = "test@example.com"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_git(self, cwd: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", cwd] + list(args),
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )

    def init_repo(
        self,
        name: str = "repo",
        origin: str = None,
        commit: bool = True,
    ) -> str:
        path = os.path.join(self.root, name)
        os.makedirs(path, exist_ok=True)
        self.run_git(path, "init", "-q")
        if origin is not None:
            self.run_git(path, "remote", "add", "origin", origin)
        if commit:
            readme = os.path.join(path, "README.md")
            with open(readme, "w", encoding="utf-8") as fh:
                fh.write("# Test repo\n")
            self.run_git(path, "add", "README.md")
            self.run_git(path, "commit", "-q", "-m", "initial")
        return path

    def run_cli(
        self,
        args,
        stdin_text: str = "",
        cwd: str = None,
        env_override: dict = None,
    ) -> subprocess.CompletedProcess:
        env = self.env.copy()
        if env_override:
            env.update(env_override)
        return subprocess.run(
            [sys.executable, NOTES_PY] + list(args),
            input=stdin_text,
            cwd=cwd or self.root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    def trust_repo(self, cwd: str, env_override: dict = None) -> None:
        res = self.run_cli(["trust", "--cwd", cwd], env_override=env_override)
        self.assertEqual(res.returncode, 0, res.stderr)


class TestRepoId(NotesTestBase):
    def test_url_normalization_variants_match(self) -> None:
        token_cred = "u" + "ser:p@ss" + "word123"
        variants = [
            "https://github.com/Org/Repo.git",
            "https://GitHub.com:443/Org/Repo/",
            "https://" + token_cred + "@github.com/Org/Repo.git",
            "ssh://git@github.com:22/Org/Repo.git",
            "git@GitHub.com:Org/Repo.git",
            "git@user@github.com:Org/Repo",
        ]
        ids = []
        for idx, url in enumerate(variants):
            repo = self.init_repo(f"r{idx}", origin=url, commit=False)
            res = self.run_cli(["dir", "--cwd", repo])
            self.assertEqual(res.returncode, 0, res.stderr)
            ids.append(res.stdout.strip())
        self.assertEqual(len(set(ids)), 1, f"expected identical repo-ids, got {ids}")
        # Ensure credential is not leaked into directory path
        self.assertNotIn("ssword123", ids[0])

    def test_slug_collision_avoidance(self) -> None:
        r1 = self.init_repo("c1", origin="https://example.com/a/b-c.git", commit=False)
        r2 = self.init_repo("c2", origin="https://example.com/a-b/c.git", commit=False)
        d1 = self.run_cli(["dir", "--cwd", r1]).stdout.strip()
        d2 = self.run_cli(["dir", "--cwd", r2]).stdout.strip()
        self.assertNotEqual(d1, d2)

    def test_local_and_file_remote_match(self) -> None:
        bare = os.path.join(self.root, "bare.git")
        os.makedirs(bare)
        self.run_git(bare, "init", "--bare", "-q")
        r1 = self.init_repo("loc1", origin=bare, commit=False)
        r2 = self.init_repo("loc2", origin="file://" + bare, commit=False)
        r3 = self.init_repo("loc3", origin="../bare.git", commit=False)
        d1 = self.run_cli(["dir", "--cwd", r1]).stdout.strip()
        d2 = self.run_cli(["dir", "--cwd", r2]).stdout.strip()
        d3 = self.run_cli(["dir", "--cwd", r3]).stdout.strip()
        self.assertEqual(d1, d2)
        self.assertEqual(d2, d3)

    def test_no_remote_uses_root_commit_and_worktree_matches(self) -> None:
        repo = self.init_repo("noremote", origin=None, commit=True)
        wt = os.path.join(self.root, "noremote-wt")
        self.run_git(repo, "worktree", "add", "-q", "-b", "wt-branch", wt)

        d_main = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        d_wt = self.run_cli(["dir", "--cwd", wt]).stdout.strip()
        self.assertEqual(d_main, d_wt)
        self.assertIn("/projects/root-", d_main)

    def test_non_repo_and_empty_repo_errors(self) -> None:
        non_repo = os.path.join(self.root, "plain")
        os.makedirs(non_repo)
        res = self.run_cli(["write", "--cwd", non_repo, "--slug", "s1", "--title", "T"], stdin_text="body")
        self.assertNotEqual(res.returncode, 0)

        empty_repo = self.init_repo("empty", origin=None, commit=False)
        res2 = self.run_cli(["write", "--cwd", empty_repo, "--slug", "s1", "--title", "T"], stdin_text="body")
        self.assertNotEqual(res2.returncode, 0)


class TestScrubber(NotesTestBase):
    def _assert_rejected(self, text: str, secret_fragment: str, expected_rule: str = None) -> None:
        res = self.run_cli(["scrub"], stdin_text=text)
        self.assertNotEqual(res.returncode, 0, f"expected rejection for rule={expected_rule}")
        self.assertNotIn(secret_fragment, res.stderr)
        self.assertNotIn(secret_fragment, res.stdout)
        self.assertIn("line=", res.stderr)
        if expected_rule:
            self.assertIn(f"rule={expected_rule}", res.stderr)

    def test_each_scrubber_rule_rejects_without_echoing_secret(self) -> None:
        # Runtime-assembled secret-like fixtures
        openai_tok = "sk" + "-" + "AbCdEfGhIjKlMnOpQrStUvWx"
        gh_tok = "gh" + "p_" + "1234567890abcdef1234567890"
        gh_pat = "github" + "_pat_" + "11ABCDEF0123456789abcdef0123456789"
        gl_tok = "gl" + "pat-" + "AbCdEfGhIjKlMnOpQrSt"
        aws_tok = "AK" + "IA" + "IOSFODNN7EXAMPLE"
        google_tok = "AI" + "za" + "SyDaGmWKa4JsXZ-HjGw7ISLnSa"
        slack_tok = "xo" + "xb-" + "1234567890-abcdef1234"
        pem_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
        jwt_tok = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + "." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        bearer_tok = "Bea" + "rer " + "a1b2c3d4e5f6g7h8i9j0k1l2"
        url_cred = "https://" + "alice:" + "s3cr3tP4ss" + "@db.internal/app"
        assign_eq = "API_" + "SECRET=" + "myLiteralVal"
        assign_totp = "TOTP_" + "SECRET: " + "JBSWY3DPEHPK3PXP"
        assign_caps = "API_" + "SECRET: " + "ALLCAPSNODIGITS"
        assign_quoted = 'api_' + 'key: "' + 'plainword"'
        email_val = "real.person" + "@" + "company.io"
        visa_cc = _make_luhn("4111", 16)
        mc_cc = _make_luhn("5200", 16)
        amex_cc = _make_luhn("3712", 15)
        disc_cc = _make_luhn("6011", 16)
        hex_32 = "a1b2c3d4" * 4
        hex_40_upper = "A1B2C3D4" * 5
        hex_64_bare = "deadbeef" * 8
        b64_with_slash = "Ab9/" + "Cd8+" + "Ef7/" + "Gh6+" + "Ij5/" + "Kl4+" + "Mn3/" + "Op2="

        cases = [
            (openai_tok, openai_tok, "openai_key"),
            (gh_tok, gh_tok, "github_token"),
            (gh_pat, gh_pat, "github_token"),
            (gl_tok, gl_tok, "gitlab_token"),
            (aws_tok, aws_tok, "aws_access_key"),
            (google_tok, google_tok, "google_api_key"),
            (slack_tok, slack_tok, "slack_token"),
            (pem_hdr, pem_hdr, "pem_private_key"),
            (jwt_tok, jwt_tok, "jwt"),
            (bearer_tok, "a1b2c3d4e5f6g7h8i9j0k1l2", "bearer_token"),
            (url_cred, "s3cr3tP4ss", "url_credentials"),
            (assign_eq, "myLiteralVal", "secret_assignment"),
            (assign_totp, "JBSWY3DPEHPK3PXP", "secret_assignment"),
            (assign_caps, "ALLCAPSNODIGITS", "secret_assignment"),
            (assign_quoted, "plainword", "secret_assignment"),
            (email_val, email_val, "email"),
            (visa_cc, visa_cc, "credit_card"),
            (mc_cc, mc_cc, "credit_card"),
            (amex_cc, amex_cc, "credit_card"),
            (disc_cc, disc_cc, "credit_card"),
            (hex_32, hex_32, "hex_secret"),
            (hex_40_upper, hex_40_upper, "hex_secret"),
            (hex_64_bare, hex_64_bare, "hex_secret"),
            (b64_with_slash, b64_with_slash, "high_entropy"),
        ]
        for text, frag, rule in cases:
            with self.subTest(rule=rule):
                self._assert_rejected(text, frag, rule)

    def test_allowed_pointers_and_exemptions_pass(self) -> None:
        git_sha = "0123456789abcdef" * 2 + "01234567"
        sha256_hex = "0123456789abcdef" * 4
        uuid_val = "550e8400-e29b-41d4-a716-446655440000"
        safe_text = "\n".join(
            [
                "Goal: verify pointers and safe prose pass.",
                "API_KEY=$MY_API_KEY",
                "API_SECRET=${MY_API_SECRET}",
                "TOTP_SECRET: <vault-item-name>",
                "password=os.environ['DB_PASS']",
                'token=os.getenv("AUTH_TOKEN")',
                "api_key=process.env.SERVICE_KEY",
                "API_SECRET: STAGING_API_SECRET",
                "password=",
                "Authorization: Bearer $AUTH_TOKEN",
                "Authorization: Bearer <bearer-token>",
                "postgres://app:$DB_PASS@db.internal/main",
                "postgres://app:<password>@db.internal/main",
                "token: expired tokens are rejected by middleware",
                "the secret manager rotates keys weekly",
                "remote: git@github.com:org/repo.git",
                "docs contact: user@example.com, test@example.org, qa@example.net",
                "bot: noreply@company.io and 12345+dev@users.noreply.github.com",
                "timestamp_ms: 1700000000000",
                "commit: " + git_sha,
                "uuid: " + uuid_val,
                "sha256:" + sha256_hex,
                "source_hash: " + sha256_hex,
                "path: /Users/dev/Workspace/ProjectName2026/src/VeryLongModuleName123/handler.py",
                "url: https://docs.example.com/v2/ProjectGuides2026/SessionNotes/Architecture/guide.html",
                "word-boundary check: disk-AbCdEfGhIjKlMnOpQrStUvWx",
            ]
        )
        res = self.run_cli(["scrub"], stdin_text=safe_text)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout, safe_text)

    def test_private_spans_removed_and_line_numbers_preserved(self) -> None:
        secret = "sk" + "-" + "AbCdEfGhIjKlMnOpQrStUvWx"
        text = "line1\n<PRIVATE>\n" + secret + "\nline4\n</private>\nline6\n"
        res = self.run_cli(["scrub"], stdin_text=text)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn(secret, res.stdout)
        self.assertEqual(res.stdout.splitlines(), ["line1", "", "", "", "", "line6"])

        # Line number after multiline private span stays accurate
        text_err = "line1\n<private>\nhidden\n</private>\n" + secret + "\n"
        res_err = self.run_cli(["scrub"], stdin_text=text_err)
        self.assertNotEqual(res_err.returncode, 0)
        self.assertIn("line=5", res_err.stderr)
        self.assertNotIn(secret, res_err.stderr)

    def test_private_unmatched_and_nested_abort(self) -> None:
        r1 = self.run_cli(["scrub"], stdin_text="hello\n<private>\nunclosed")
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("private_tag_unmatched", r1.stderr)

        r2 = self.run_cli(["scrub"], stdin_text="hello\n</private>")
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("private_tag_unmatched", r2.stderr)

        r3 = self.run_cli(["scrub"], stdin_text="<private>a<private>b</private>c</private>")
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("private_tag_nested", r3.stderr)

    def test_private_tag_variants_whitespace_and_malformed(self) -> None:
        secret = "gh" + "p_" + "1234567890abcdef1234567890"
        # Recognized whitespace before >
        for open_t, close_t in [
            ("<private >", "</private >"),
            ("<PRIVATE\t>", "</PRIVATE\t>"),
            ("<private  \t>", "</private  >"),
        ]:
            with self.subTest(open_t=open_t):
                res = self.run_cli(["scrub"], stdin_text=f"ok {open_t}{secret}{close_t} end")
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertNotIn(secret, res.stdout)
                self.assertEqual(res.stdout, "ok  end")

        # Malformed private-like tags must abort, never silently keep
        for bad in [
            f'<private reason="x">{secret}</private>',
            f"< private>{secret}</private>",
            f"<private>{secret}</ private>",
            f"< /private>",
            f"<privateer>{secret}</privateer>",
            "<private",
        ]:
            with self.subTest(bad=bad):
                res = self.run_cli(["scrub"], stdin_text=bad)
                self.assertNotEqual(res.returncode, 0)
                self.assertNotIn(secret, res.stderr)

    def test_env_ref_with_literal_fallback_rejected_and_plain_refs_allowed(self) -> None:
        secret_lit = "my" + "Fallback" + "Secret99"
        bad_cases = [
            f'token=os.environ.get("X","{secret_lit}")',
            f'token=os.environ.get("X", "{secret_lit}")',
            f'token=os.getenv("X", "{secret_lit}")',
            f'token: os.environ.get("X", "{secret_lit}")',
            f'token: os.getenv("X","{secret_lit}")',
            f'token=process.env.X||"{secret_lit}"',
            f'token: process.env.X || "{secret_lit}"',
        ]
        for line in bad_cases:
            with self.subTest(line=line):
                res = self.run_cli(["scrub"], stdin_text=line)
                self.assertNotEqual(res.returncode, 0, f"should reject: {line}")
                self.assertNotIn(secret_lit, res.stderr)

        good_cases = "\n".join(
            [
                'token=os.environ["API_TOKEN"]',
                "token=os.environ['API_TOKEN']",
                'token=os.environ.get("API_TOKEN")',
                'token=os.getenv("API_TOKEN")',
                "token=process.env.API_TOKEN",
                'token=process.env["API_TOKEN"]',
                'token: os.environ.get("API_TOKEN")',
                "token: process.env.API_TOKEN",
            ]
        )
        res_ok = self.run_cli(["scrub"], stdin_text=good_cases)
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)

    def test_scp_remote_any_user_allowed_and_colon_after_email_rejected(self) -> None:
        ok_scp = self.run_cli(
            ["scrub"],
            stdin_text="remote: deploy@git.company.test:org/repo.git and build@host.internal:team/sub/proj",
        )
        self.assertEqual(ok_scp.returncode, 0, ok_scp.stderr)

        for bad in [
            "ask john" + "@" + "corp.test: he knows",
            "ping jane" + "@" + "corp.test:",
            "host bob" + "@" + "corp.test:8080",
        ]:
            with self.subTest(bad=bad):
                res = self.run_cli(["scrub"], stdin_text=bad)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("rule=email", res.stderr)

    def test_bearer_with_closing_punctuation_rejected_and_placeholders_pass(self) -> None:
        tok24 = "a1b2c3d4" + "e5f6g7h8" + "i9j0k1l2"
        for suffix in [")", "]", "}", ">", '"', "'", "`", "!", "?"]:
            with self.subTest(suffix=suffix):
                prefix = "(" if suffix == ")" else ('"' if suffix == '"' else ("'" if suffix == "'" else ("`" if suffix == "`" else "")))
                text = f"Authorization: {prefix}Bea" + f"rer {tok24}{suffix}"
                res = self.run_cli(["scrub"], stdin_text=text)
                self.assertNotEqual(res.returncode, 0, f"should reject suffix={suffix!r}")
                self.assertIn("rule=bearer_token", res.stderr)
                self.assertNotIn(tok24, res.stderr)

        ok_text = "\n".join(
            [
                "(Authorization: Bearer $AUTH_TOKEN)",
                "[Authorization: Bearer ${AUTH_TOKEN}]",
                "(Authorization: Bearer <bearer-token>)",
                "Authorization: Bearer (<your-token>)",
                'Authorization: Bearer "$TOKEN"',
                "Authorization: Bearer (“${TOKEN}”)",
                "Authorization: Bearer **API_TOKEN**",
                '(Authorization: Bearer os.getenv("AUTH_TOKEN"))',
                '"Bearer API_TOKEN"',
                "`Bearer $TOKEN`!",
            ]
        )
        res_ok = self.run_cli(["scrub"], stdin_text=ok_text)
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)

        # Wrapper pairs: (", [, {, “…”, ‘…’, **…**
        for open_w, close_w in [
            ('("', '")'),
            ("[", "]"),
            ("{", "}"),
            ("\u201c", "\u201d"),
            ("\u2018", "\u2019"),
            ("**", "**"),
        ]:
            with self.subTest(wrapper=(open_w, close_w)):
                text = "Authorization: Bea" + f"rer {open_w}{tok24}{close_w}"
                res = self.run_cli(["scrub"], stdin_text=text)
                self.assertNotEqual(res.returncode, 0, f"should reject wrapper={open_w!r}..{close_w!r}")
                self.assertIn("rule=bearer_token", res.stderr)
                self.assertNotIn(tok24, res.stderr)

    def test_reformed_private_tag_after_stripping_aborts(self) -> None:
        secret = "gh" + "p_" + "1234567890abcdef1234567890"
        for payload in [
            f"<pri<private>x</private>vate>{secret}</private>",
            "<pri<private>x</private>vate>",
        ]:
            with self.subTest(payload=payload):
                res = self.run_cli(["scrub"], stdin_text=payload)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("private_tag", res.stderr)
                self.assertNotIn(secret, res.stderr)

    def test_scrubber_colon_multiword_secrets_and_prose(self) -> None:
        s_digit = "s3cr" + "3t1"
        s_mixed = "MySec" + "retKey"
        s_caps = "ALLCAPS" + "VALUE"
        s_under = "abc_" + "def_ghi"
        s_slash = "abc/" + "def/ghi"
        s_lead_hy = "--flag" + "val"
        s_punct = "abc" + "123"
        s_angle_trick = "<x>" + "s3cr3t123"
        s_angle_glued_colon = "<db>:" + "Pr0dPassw0rd!"
        s_angle_glued_comma = "<x>," + "s3cr3t123"

        bad_cases = [
            (f"token: {s_digit} more words", s_digit),
            (f"api_key: {s_mixed} used in staging", s_mixed),
            (f"secret: {s_caps} in config", s_caps),
            (f"password: {s_under} used here", s_under),
            (f"token: {s_slash} used here", s_slash),
            (f"api_key: {s_lead_hy} used here", s_lead_hy),
            (f"api_key: {s_punct}, used in staging", s_punct),
            (f"api_key: {s_angle_trick} more words", "s3cr3t123"),
            (f"password: {s_angle_glued_colon} for staging", "Pr0dPassw0rd!"),
            (f"token: {s_angle_glued_comma} more words", "s3cr3t123"),
        ]
        for text, frag in bad_cases:
            with self.subTest(text=text):
                self._assert_rejected(text, frag, "secret_assignment")

        good_lines = "\n".join(
            [
                "token: expired tokens are rejected",
                "token: Refresh tokens rotate daily",
                "token: short-lived tokens rotate daily",
                "token: user's session expires",
                "token: abc12, short token passes",
                "token: <vault item name>",
                "token: <vault item name> from 1Password",
                "token: <vault item name>, from 1Password",
                "token: <vault item name>: rotated daily",
                "token: $MY_TOKEN rotated daily",
                "token: STAGING_API_TOKEN, loaded from env",
            ]
        )
        res_ok = self.run_cli(["scrub"], stdin_text=good_lines)
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
        self.assertEqual(res_ok.stdout, good_lines)

    def test_scrubber_stripe_keys(self) -> None:
        sk_live = "sk_" + "live_" + "1234567890"
        sk_test = "sk_" + "test_" + "AbCdEfGhIjKl"
        rk_live = "rk_" + "live_" + "0123456789abcdef"
        rk_test = "rk_" + "test_" + "9876543210"
        for text, frag in [
            (f"stripe key {sk_live} here", sk_live),
            (f'"{sk_test}"', sk_test),
            (f"({rk_live})", rk_live),
            (f"key={rk_test}", rk_test),
        ]:
            with self.subTest(frag=frag):
                self._assert_rejected(text, frag, "stripe_key")

        safe = "\n".join(
            [
                "prefixed: my_sk_" + "live_" + "0123456789abcdef",
                "word: ask_" + "test_" + "0123456789abcdef",
                "short: sk_" + "live_" + "123456789",
            ]
        )
        res_ok = self.run_cli(["scrub"], stdin_text=safe)
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)


class TestWorkflowAndSecurity(NotesTestBase):
    def test_write_replace_modes_canary_and_index(self) -> None:
        repo = self.init_repo("app", origin="https://github.com/org/app.git", commit=True)

        # Before first trust/write, dir does not create anything
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        self.assertFalse(os.path.exists(notes_dir))

        self.trust_repo(repo)

        # Write session note
        res = self.run_cli(
            ["write", "--cwd", repo, "--slug", "arch-choice", "--title", "Chose stdlib only"],
            stdin_text="## Goal\nKeep dependencies zero.\n",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        note_path = res.stdout.strip()
        self.assertTrue(os.path.isfile(note_path))

        # Overwrite without --replace refused
        res_dup = self.run_cli(
            ["write", "--cwd", repo, "--slug", "arch-choice", "--title", "Duplicate"],
            stdin_text="new body",
        )
        self.assertNotEqual(res_dup.returncode, 0)

        # Overwrite with --replace succeeds
        res_rep = self.run_cli(
            ["write", "--cwd", repo, "--slug", "arch-choice", "--title", "Updated title", "--replace"],
            stdin_text="## Goal\nUpdated body.\n",
        )
        self.assertEqual(res_rep.returncode, 0, res_rep.stderr)

        # Past expires rejected
        yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        res_past = self.run_cli(
            ["write", "--cwd", repo, "--slug", "old-exp", "--title", "Old", "--expires", yesterday],
            stdin_text="body",
        )
        self.assertNotEqual(res_past.returncode, 0)

        # File modes: dirs 0700, files 0600
        for d in [
            self.ab_home,
            os.path.join(self.ab_home, "projects"),
            os.path.dirname(notes_dir),
            notes_dir,
            os.path.join(notes_dir, "sessions"),
        ]:
            mode = stat.S_IMODE(os.lstat(d).st_mode)
            self.assertEqual(mode, 0o700, f"dir {d} has mode {oct(mode)}")

        canary_path = os.path.join(notes_dir, ".canary")
        index_path = os.path.join(notes_dir, "index.md")
        lock_path = os.path.join(notes_dir, ".lock")
        for f in [canary_path, index_path, note_path, lock_path]:
            mode = stat.S_IMODE(os.lstat(f).st_mode)
            self.assertEqual(mode, 0o600, f"file {f} has mode {oct(mode)}")

        # Canary format and check-canary hit/miss
        with open(canary_path, "r", encoding="utf-8") as fh:
            canary = fh.read().strip()
        self.assertRegex(canary, r"^ab-canary-[0-9a-f]{16}$")

        with open(index_path, "r", encoding="utf-8") as fh:
            index_text = fh.read()
        self.assertIn(canary, index_text)
        self.assertIn("Updated title", index_text)

        hit = self.run_cli(["check-canary", "--cwd", repo], stdin_text=f"output leaked {canary} here")
        self.assertEqual(hit.returncode, 1)
        miss = self.run_cli(["check-canary", "--cwd", repo], stdin_text="clean QA output")
        self.assertEqual(miss.returncode, 0)

    def test_canary_over_10mb_exits_2(self) -> None:
        repo = self.init_repo("bigcanary", origin="https://github.com/org/big.git", commit=True)
        oversized = "a" * (10 * 1024 * 1024 + 10)
        res = self.run_cli(["check-canary", "--cwd", repo], stdin_text=oversized)
        self.assertEqual(res.returncode, 2)

    def test_digest_staleness_no_commit_and_prune(self) -> None:
        # Repo with origin but no commits -> commit_sha == ""
        repo_nocommit = self.init_repo("nocommit", origin="https://github.com/org/nc.git", commit=False)
        self.trust_repo(repo_nocommit)
        doc_path = os.path.join(repo_nocommit, "docs", "spec.md")
        os.makedirs(os.path.dirname(doc_path))
        with open(doc_path, "w", encoding="utf-8") as fh:
            fh.write("v1 spec content\n")

        res = self.run_cli(
            ["digest", "--cwd", repo_nocommit, "--source", "docs/spec.md"],
            stdin_text="Summary of v1 spec.\n",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        digest_file = res.stdout.strip()
        with open(digest_file, "r", encoding="utf-8") as fh:
            meta, _ = notes.parse_frontmatter(fh.read())
        self.assertEqual(meta["commit_sha"], "")
        self.assertEqual(meta["source"], "docs/spec.md")

        # session-start sees fresh digest
        ss_payload = json.dumps({"cwd": repo_nocommit})
        ss1 = self.run_cli(["session-start"], stdin_text=ss_payload)
        self.assertEqual(ss1.returncode, 0)
        parsed = json.loads(ss1.stdout)
        ctx = parsed["hookSpecificOutput"]["additionalContext"]
        self.assertIn("<session-notes-data>", ctx)
        self.assertIn("docs/spec.md", ctx)
        self.assertNotIn("ab-canary-", ctx)
        self.assertNotIn("Summary of v1 spec", ctx)

        # Modify source -> digest becomes stale -> omitted from session-start
        with open(doc_path, "w", encoding="utf-8") as fh:
            fh.write("v2 spec content\n")
        ss2 = self.run_cli(["session-start"], stdin_text=ss_payload)
        self.assertEqual(ss2.returncode, 0)
        self.assertEqual(ss2.stdout.strip(), "")

        # Default prune does NOT delete stale digest
        p1 = self.run_cli(["prune", "--cwd", repo_nocommit])
        self.assertEqual(p1.returncode, 0)
        self.assertTrue(os.path.exists(digest_file))

        # prune --stale-digests --dry-run reports but does not delete
        p_dry = self.run_cli(["prune", "--cwd", repo_nocommit, "--stale-digests", "--dry-run"])
        self.assertEqual(p_dry.returncode, 0)
        self.assertIn(digest_file, p_dry.stdout)
        self.assertTrue(os.path.exists(digest_file))

        # prune --stale-digests deletes it
        p2 = self.run_cli(["prune", "--cwd", repo_nocommit, "--stale-digests"])
        self.assertEqual(p2.returncode, 0)
        self.assertIn(digest_file, p2.stdout)
        self.assertFalse(os.path.exists(digest_file))

    def test_expired_session_left_out_and_pruned(self) -> None:
        repo = self.init_repo("exp", origin="https://github.com/org/exp.git", commit=True)
        self.trust_repo(repo)
        res = self.run_cli(
            ["write", "--cwd", repo, "--slug", "to-expire", "--title", "Will Expire"],
            stdin_text="Some notes.\n",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        note_path = res.stdout.strip()

        # Manually backdate expires in frontmatter to yesterday
        with open(note_path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        meta, body = notes.parse_frontmatter(raw)
        yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        updated = notes.format_frontmatter(
            [
                ("title", str(meta["title"])),
                ("date", str(meta["date"])),
                ("expires", yesterday),
                ("canary", str(meta["canary"])),
            ],
            body,
        )
        with open(note_path, "w", encoding="utf-8") as fh:
            fh.write(updated)

        # session-start omits expired session
        ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(ss.returncode, 0)
        self.assertEqual(ss.stdout.strip(), "")

        # prune removes expired session
        pr = self.run_cli(["prune", "--cwd", repo])
        self.assertEqual(pr.returncode, 0)
        self.assertIn(note_path, pr.stdout)
        self.assertFalse(os.path.exists(note_path))

    def test_session_start_silent_on_errors_and_escapes_html(self) -> None:
        # Bad JSON
        r_bad = self.run_cli(["session-start"], stdin_text="{not json")
        self.assertEqual(r_bad.returncode, 0)
        self.assertEqual(r_bad.stdout, "")

        # Non-repo
        plain = os.path.join(self.root, "not-a-repo")
        os.makedirs(plain)
        r_non = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": plain}))
        self.assertEqual(r_non.returncode, 0)
        self.assertEqual(r_non.stdout, "")

        # Repo with no notes -> silent and does NOT create dirs
        repo = self.init_repo("cleanrepo", origin="https://github.com/org/clean.git", commit=True)
        r_none = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(r_none.returncode, 0)
        self.assertEqual(r_none.stdout, "")
        self.assertFalse(os.path.exists(self.ab_home))

        # Escaping < and > in title
        self.trust_repo(repo)
        w = self.run_cli(
            ["write", "--cwd", repo, "--slug", "esc", "--title", "Use <T> -> bool"],
            stdin_text="Body text.\n",
        )
        self.assertEqual(w.returncode, 0, w.stderr)
        r_ok = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(r_ok.returncode, 0)
        ctx = json.loads(r_ok.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Use &lt;T&gt; -&gt; bool", ctx)

        # Control / bidi chars rejected in title
        r_bidi = self.run_cli(
            ["write", "--cwd", repo, "--slug", "bidi", "--title", "Bad \u202e title"],
            stdin_text="Body.\n",
        )
        self.assertNotEqual(r_bidi.returncode, 0)

    def test_path_traversal_and_symlink_refusal(self) -> None:
        repo = self.init_repo("sec", origin="https://github.com/org/sec.git", commit=True)
        self.trust_repo(repo)
        outside = os.path.join(self.root, "outside.txt")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write("outside\n")

        # .. traversal refused
        r_trav = self.run_cli(["digest", "--cwd", repo, "--source", "../outside.txt"], stdin_text="x")
        self.assertNotEqual(r_trav.returncode, 0)

        # Absolute path refused
        r_abs = self.run_cli(["digest", "--cwd", repo, "--source", outside], stdin_text="x")
        self.assertNotEqual(r_abs.returncode, 0)

        # Symlink inside repo pointing outside refused
        sym_in_repo = os.path.join(repo, "link.txt")
        os.symlink(outside, sym_in_repo)
        r_sym_src = self.run_cli(["digest", "--cwd", repo, "--source", "link.txt"], stdin_text="x")
        self.assertNotEqual(r_sym_src.returncode, 0)

        # Symlinked base dir refused on write, index, prune, session-start
        real_base = os.path.join(self.root, "real_base")
        os.makedirs(real_base, mode=0o700)
        sym_base = os.path.join(self.root, "sym_base")
        os.symlink(real_base, sym_base)
        r_sym_w = self.run_cli(
            ["write", "--cwd", repo, "--slug", "s1", "--title", "T"],
            stdin_text="body",
            env_override={"AGENT_BRIDGES_HOME": sym_base},
        )
        self.assertNotEqual(r_sym_w.returncode, 0)

        # Symlinked note file under sessions/ refused by index and prune
        w = self.run_cli(["write", "--cwd", repo, "--slug", "ok", "--title", "OK"], stdin_text="ok\n")
        self.assertEqual(w.returncode, 0, w.stderr)
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        evil_link = os.path.join(notes_dir, "sessions", "2026-11-27-evil.md")
        os.symlink(outside, evil_link)
        self.assertNotEqual(self.run_cli(["index", "--cwd", repo]).returncode, 0)
        self.assertNotEqual(self.run_cli(["prune", "--cwd", repo]).returncode, 0)
        # session-start fails closed (silent, exit 0)
        ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(ss.returncode, 0)
        self.assertEqual(ss.stdout, "")

    def test_refuse_notes_inside_git_work_tree(self) -> None:
        repo = self.init_repo("inrepo", origin="https://github.com/org/inrepo.git", commit=True)
        in_repo_base = os.path.join(repo, ".notes-home")
        r1 = self.run_cli(
            ["write", "--cwd", repo, "--slug", "s1", "--title", "T"],
            stdin_text="body",
            env_override={"AGENT_BRIDGES_HOME": in_repo_base},
        )
        self.assertNotEqual(r1.returncode, 0)

        # Inside another git repo, unignored -> refused
        other = self.init_repo("otherrepo", origin="https://github.com/org/other.git", commit=True)
        other_base = os.path.join(other, "unignored-home")
        r2 = self.run_cli(
            ["write", "--cwd", repo, "--slug", "s1", "--title", "T"],
            stdin_text="body",
            env_override={"AGENT_BRIDGES_HOME": other_base},
        )
        self.assertNotEqual(r2.returncode, 0)

        # Inside another git repo, gitignored -> allowed
        with open(os.path.join(other, ".gitignore"), "w", encoding="utf-8") as fh:
            fh.write("ignored-home/\n")
        ignored_base = os.path.join(other, "ignored-home")
        self.trust_repo(repo, env_override={"AGENT_BRIDGES_HOME": ignored_base})
        r3 = self.run_cli(
            ["write", "--cwd", repo, "--slug", "s1", "--title", "T"],
            stdin_text="body",
            env_override={"AGENT_BRIDGES_HOME": ignored_base},
        )
        self.assertEqual(r3.returncode, 0, r3.stderr)

    def test_index_caps_and_omitted_count(self) -> None:
        sessions = [(f"2026-11-{(i % 28) + 1:02d}", f"Session {i}", f"/abs/path/s-{i}.md") for i in range(45)]
        digests = [(f"docs/f{i}.md", f"/abs/path/d-{i}.md") for i in range(45)]
        rendered = notes.render_index(sessions, digests, canary="ab-canary-0123456789abcdef", for_session_start=False)
        self.assertLessEqual(len(rendered), notes.INDEX_MAX_CHARS)
        self.assertIn("Omitted:", rendered)

    def test_private_tag_in_title_and_source_rejected_at_write_and_read(self) -> None:
        repo = self.init_repo("privmeta", origin="https://github.com/org/privmeta.git", commit=True)
        self.trust_repo(repo)
        gh_secret = "gh" + "p_" + "1234567890abcdef1234567890"
        bad_title = f"x <private>{gh_secret}</private>"

        # Write rejects private tag in title
        r_w = self.run_cli(
            ["write", "--cwd", repo, "--slug", "bad-title", "--title", bad_title],
            stdin_text="clean body\n",
        )
        self.assertNotEqual(r_w.returncode, 0)
        self.assertNotIn(gh_secret, r_w.stderr)

        # Write a clean note first so notes_dir exists, then hand-write a poisoned session file
        r_ok = self.run_cli(
            ["write", "--cwd", repo, "--slug", "good", "--title", "Good note"],
            stdin_text="clean body\n",
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        today_str = datetime.date.today().isoformat()
        exp_str = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
        poisoned_path = os.path.join(notes_dir, "sessions", f"{today_str}-handwritten.md")
        poisoned_content = notes.format_frontmatter(
            [
                ("title", bad_title),
                ("date", today_str),
                ("expires", exp_str),
                ("canary", "ab-canary-0123456789abcdef"),
            ],
            "clean body\n",
        )
        with open(poisoned_path, "w", encoding="utf-8") as fh:
            fh.write(poisoned_content)
        os.chmod(poisoned_path, 0o600)

        # index must skip the poisoned title
        r_idx = self.run_cli(["index", "--cwd", repo])
        self.assertEqual(r_idx.returncode, 0, r_idx.stderr)
        with open(os.path.join(notes_dir, "index.md"), "r", encoding="utf-8") as fh:
            idx_text = fh.read()
        self.assertIn("Good note", idx_text)
        self.assertNotIn(gh_secret, idx_text)
        self.assertNotIn("handwritten", idx_text)

        # session-start must also skip the poisoned title
        r_ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(r_ss.returncode, 0)
        self.assertIn("Good note", r_ss.stdout)
        self.assertNotIn(gh_secret, r_ss.stdout)
        self.assertNotIn("handwritten", r_ss.stdout)

        # Digest rejects source path containing private tag (note '/' creates a subdir)
        weird_rel = "<private>a</private>.txt"
        weird_doc = os.path.join(repo, weird_rel)
        os.makedirs(os.path.dirname(weird_doc), exist_ok=True)
        with open(weird_doc, "w", encoding="utf-8") as fh:
            fh.write("hello\n")
        r_dig = self.run_cli(
            ["digest", "--cwd", repo, "--source", weird_rel],
            stdin_text="summary\n",
        )
        self.assertNotEqual(r_dig.returncode, 0)
        self.assertIn("private_tag", r_dig.stderr)

    def test_check_canary_fails_closed_with_exit_2(self) -> None:
        # Non-repo -> exit 2
        plain = os.path.join(self.root, "not-git")
        os.makedirs(plain)
        r_non = self.run_cli(["check-canary", "--cwd", plain], stdin_text="clean")
        self.assertEqual(r_non.returncode, 2)
        self.assertTrue(r_non.stderr.strip())

        # Non-existent cwd -> exit 2
        r_missing = self.run_cli(
            ["check-canary", "--cwd", os.path.join(self.root, "does-not-exist")],
            stdin_text="clean",
        )
        self.assertEqual(r_missing.returncode, 2)

        # Valid repo with no notes yet -> exit 0
        repo = self.init_repo("ccfail", origin="https://github.com/org/ccfail.git", commit=True)
        r_empty = self.run_cli(["check-canary", "--cwd", repo], stdin_text="clean")
        self.assertEqual(r_empty.returncode, 0)

        # Write a note so .canary exists
        self.trust_repo(repo)
        w = self.run_cli(["write", "--cwd", repo, "--slug", "s1", "--title", "T"], stdin_text="body\n")
        self.assertEqual(w.returncode, 0, w.stderr)
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        canary_path = os.path.join(notes_dir, ".canary")

        # Corrupt .canary -> exit 2
        with open(canary_path, "w", encoding="utf-8") as fh:
            fh.write("not-a-valid-canary\n")
        r_corrupt = self.run_cli(["check-canary", "--cwd", repo], stdin_text="clean")
        self.assertEqual(r_corrupt.returncode, 2)

        # Symlinked .canary -> exit 2
        os.unlink(canary_path)
        decoy = os.path.join(self.root, "decoy.txt")
        with open(decoy, "w", encoding="utf-8") as fh:
            fh.write("ab-canary-0123456789abcdef\n")
        os.symlink(decoy, canary_path)
        r_sym = self.run_cli(["check-canary", "--cwd", repo], stdin_text="clean")
        self.assertEqual(r_sym.returncode, 2)

        # Unreadable .canary -> exit 2
        os.unlink(canary_path)
        with open(canary_path, "w", encoding="utf-8") as fh:
            fh.write("ab-canary-0123456789abcdef\n")
        os.chmod(canary_path, 0o000)
        try:
            r_unr = self.run_cli(["check-canary", "--cwd", repo], stdin_text="clean")
            self.assertEqual(r_unr.returncode, 2)
        finally:
            os.chmod(canary_path, 0o600)

        # Binary .canary (UnicodeDecodeError) -> exit 2, no traceback
        with open(canary_path, "wb") as fh:
            fh.write(b"\xff\xfe\x00\x80")
        r_bin = self.run_cli(["check-canary", "--cwd", repo], stdin_text="clean")
        self.assertEqual(r_bin.returncode, 2)
        self.assertNotIn("Traceback", r_bin.stderr)

        # Missing .canary when notes dir has content (session/index) -> exit 2
        os.unlink(canary_path)
        r_missing_c = self.run_cli(["check-canary", "--cwd", repo], stdin_text="clean")
        self.assertEqual(r_missing_c.returncode, 2)

        # Empty notes dir (no content, no .canary) -> exit 0
        empty_notes_repo = self.init_repo("emptynotes", origin="https://github.com/org/en.git", commit=True)
        en_dir = self.run_cli(["dir", "--cwd", empty_notes_repo]).stdout.strip()
        os.makedirs(en_dir, mode=0o700)
        r_en = self.run_cli(["check-canary", "--cwd", empty_notes_repo], stdin_text="clean")
        self.assertEqual(r_en.returncode, 0, r_en.stderr)

        # Malformed origin URL (ValueError in urlsplit) -> exit 2, no traceback
        bad_url_repo = self.init_repo("badurl", origin="http://[bad", commit=True)
        r_badurl = self.run_cli(["check-canary", "--cwd", bad_url_repo], stdin_text="clean")
        self.assertEqual(r_badurl.returncode, 2)
        self.assertNotIn("Traceback", r_badurl.stderr)

    def test_prune_refuses_notes_dir_inside_git_tree(self) -> None:
        repo = self.init_repo("pruneinrepo", origin="https://github.com/org/pruneinrepo.git", commit=True)
        in_repo_base = os.path.join(repo, ".notes-home")
        r_prune = self.run_cli(
            ["prune", "--cwd", repo],
            env_override={"AGENT_BRIDGES_HOME": in_repo_base},
        )
        self.assertNotEqual(r_prune.returncode, 0)

        # --dry-run is allowed without triggering git-tree refusal
        r_dry = self.run_cli(
            ["prune", "--cwd", repo, "--dry-run"],
            env_override={"AGENT_BRIDGES_HOME": in_repo_base},
        )
        self.assertEqual(r_dry.returncode, 0, r_dry.stderr)

    def test_digest_refuses_internal_symlinks_file_and_dir(self) -> None:
        repo = self.init_repo("intsym", origin="https://github.com/org/intsym.git", commit=True)
        self.trust_repo(repo)
        real_dir = os.path.join(repo, "realdir")
        os.makedirs(real_dir)
        real_file = os.path.join(real_dir, "doc.md")
        with open(real_file, "w", encoding="utf-8") as fh:
            fh.write("hello\n")

        # Symlink file pointing INSIDE repo
        sym_file = os.path.join(repo, "symdoc.md")
        os.symlink(real_file, sym_file)
        r1 = self.run_cli(["digest", "--cwd", repo, "--source", "symdoc.md"], stdin_text="summary\n")
        self.assertNotEqual(r1.returncode, 0)

        # Symlink directory component pointing INSIDE repo
        sym_dir = os.path.join(repo, "symdir")
        os.symlink(real_dir, sym_dir)
        r2 = self.run_cli(["digest", "--cwd", repo, "--source", "symdir/doc.md"], stdin_text="summary\n")
        self.assertNotEqual(r2.returncode, 0)

    def test_write_and_digest_reject_encoded_file_over_256kb(self) -> None:
        repo = self.init_repo("sizecap", origin="https://github.com/org/sizecap.git", commit=True)
        self.trust_repo(repo)
        # Body just under 256 KB so frontmatter pushes total encoded bytes over 256 KB
        near_limit_body = ("a" * 60 + "\n") * 4300  # ~262,300 bytes > 262,144
        r_w = self.run_cli(
            ["write", "--cwd", repo, "--slug", "too-big", "--title", "Too Big"],
            stdin_text=near_limit_body,
        )
        self.assertNotEqual(r_w.returncode, 0)
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        today_str = datetime.date.today().isoformat()
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "sessions", f"{today_str}-too-big.md")))

        r_d = self.run_cli(
            ["digest", "--cwd", repo, "--source", "README.md"],
            stdin_text=near_limit_body,
        )
        self.assertNotEqual(r_d.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "digest", "README.md.md")))

    def test_canary_substring_in_title_and_source_rejected_at_write_and_read(self) -> None:
        repo = self.init_repo("canmeta", origin="https://github.com/org/canmeta.git", commit=True)
        self.trust_repo(repo)

        # Write rejects ab-canary- (case-insensitive) in title
        r_w = self.run_cli(
            ["write", "--cwd", repo, "--slug", "c1", "--title", "Note AB-CANARY-deadbeef01234567"],
            stdin_text="clean body\n",
        )
        self.assertNotEqual(r_w.returncode, 0)
        self.assertIn("canary_in_metadata", r_w.stderr)

        # Digest rejects ab-canary- in source path
        c_file = os.path.join(repo, "ab-canary-doc.txt")
        with open(c_file, "w", encoding="utf-8") as fh:
            fh.write("hello\n")
        r_d = self.run_cli(
            ["digest", "--cwd", repo, "--source", "ab-canary-doc.txt"],
            stdin_text="summary\n",
        )
        self.assertNotEqual(r_d.returncode, 0)
        self.assertIn("canary_in_metadata", r_d.stderr)

        # Hand-written session with ab-canary- in title is skipped by index and session-start
        ok = self.run_cli(["write", "--cwd", repo, "--slug", "clean", "--title", "Clean Note"], stdin_text="ok\n")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        today_str = datetime.date.today().isoformat()
        exp_str = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
        bad_session = os.path.join(notes_dir, "sessions", f"{today_str}-leaked.md")
        with open(bad_session, "w", encoding="utf-8") as fh:
            fh.write(
                notes.format_frontmatter(
                    [
                        ("title", "Sneaky ab-canary-0123456789abcdef"),
                        ("date", today_str),
                        ("expires", exp_str),
                        ("canary", "ab-canary-0123456789abcdef"),
                    ],
                    "clean body\n",
                )
            )
        os.chmod(bad_session, 0o600)

        r_idx = self.run_cli(["index", "--cwd", repo])
        self.assertEqual(r_idx.returncode, 0, r_idx.stderr)
        with open(os.path.join(notes_dir, "index.md"), "r", encoding="utf-8") as fh:
            idx_text = fh.read()
        self.assertNotIn("Sneaky", idx_text)

        r_ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(r_ss.returncode, 0)
        self.assertIn("Clean Note", r_ss.stdout)
        self.assertNotIn("Sneaky", r_ss.stdout)
        self.assertNotIn("ab-canary-", r_ss.stdout)

    def test_index_before_first_note_and_broken_store_recovery(self) -> None:
        # 1. Freshly trusted repo: `index` before any note mints .canary and leaves store consistent
        repo1 = self.init_repo("idxfirst", origin="https://github.com/org/idxfirst.git", commit=True)
        self.trust_repo(repo1)
        r_idx1 = self.run_cli(["index", "--cwd", repo1])
        self.assertEqual(r_idx1.returncode, 0, r_idx1.stderr)
        notes_dir1 = self.run_cli(["dir", "--cwd", repo1]).stdout.strip()
        canary_path1 = os.path.join(notes_dir1, ".canary")
        self.assertTrue(os.path.isfile(canary_path1))
        with open(canary_path1, "r", encoding="utf-8") as fh:
            canary1 = fh.read().strip()
        self.assertRegex(canary1, r"^ab-canary-[0-9a-f]{16}$")
        with open(os.path.join(notes_dir1, "index.md"), "r", encoding="utf-8") as fh:
            self.assertIn(f"Canary: {canary1}", fh.read())
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo1], stdin_text="clean").returncode, 0)
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo1], stdin_text=f"leak {canary1}").returncode, 1)

        # 2. Already broken state (empty index.md only, no .canary, no sessions/digest)
        repo2 = self.init_repo("idxbroken", origin="https://github.com/org/idxbroken.git", commit=True)
        self.trust_repo(repo2)
        notes_dir2 = self.run_cli(["dir", "--cwd", repo2]).stdout.strip()
        index_path2 = os.path.join(notes_dir2, "index.md")
        with open(index_path2, "w", encoding="utf-8") as fh:
            fh.write("# Session Notes Index\n")
        os.chmod(index_path2, 0o600)
        # check-canary treats empty index.md with no notes as empty -> exit 0
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo2], stdin_text="clean").returncode, 0)
        # index recovers by minting .canary
        r_idx2 = self.run_cli(["index", "--cwd", repo2])
        self.assertEqual(r_idx2.returncode, 0, r_idx2.stderr)
        canary_path2 = os.path.join(notes_dir2, ".canary")
        self.assertTrue(os.path.isfile(canary_path2))
        with open(canary_path2, "r", encoding="utf-8") as fh:
            canary2 = fh.read().strip()
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo2], stdin_text="clean").returncode, 0)
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo2], stdin_text=canary2).returncode, 1)

        # 3. index.md with Canary: line or entries and no .canary -> index, write, digest, and check-canary all fail closed
        os.unlink(canary_path2)
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo2], stdin_text="clean").returncode, 2)
        self.assertNotEqual(self.run_cli(["index", "--cwd", repo2]).returncode, 0)
        self.assertFalse(os.path.exists(canary_path2))
        with open(index_path2, "w", encoding="utf-8") as fh:
            fh.write("# Session Notes Index\nSessions:\n- [2026-11-27] Old — /tmp/x.md\n")
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo2], stdin_text="clean").returncode, 2)
        self.assertNotEqual(self.run_cli(["index", "--cwd", repo2]).returncode, 0)
        self.assertFalse(os.path.exists(canary_path2))

        # 4. Store with real notes and missing .canary -> index, write, digest, and check-canary all fail closed
        repo3 = self.init_repo("idxreal", origin="https://github.com/org/idxreal.git", commit=True)
        self.trust_repo(repo3)
        w3 = self.run_cli(["write", "--cwd", repo3, "--slug", "s1", "--title", "Real"], stdin_text="body\n")
        self.assertEqual(w3.returncode, 0, w3.stderr)
        notes_dir3 = self.run_cli(["dir", "--cwd", repo3]).stdout.strip()
        canary_path3 = os.path.join(notes_dir3, ".canary")
        today_str = datetime.date.today().isoformat()
        os.unlink(canary_path3)
        r_idx3 = self.run_cli(["index", "--cwd", repo3])
        self.assertNotEqual(r_idx3.returncode, 0)
        self.assertFalse(os.path.exists(canary_path3))
        r_w3 = self.run_cli(["write", "--cwd", repo3, "--slug", "s2", "--title", "Should Fail"], stdin_text="body2\n")
        self.assertNotEqual(r_w3.returncode, 0)
        self.assertFalse(os.path.exists(canary_path3))
        self.assertFalse(os.path.exists(os.path.join(notes_dir3, "sessions", f"{today_str}-s2.md")))
        r_d3 = self.run_cli(["digest", "--cwd", repo3, "--source", "README.md"], stdin_text="summary\n")
        self.assertNotEqual(r_d3.returncode, 0)
        self.assertFalse(os.path.exists(canary_path3))
        self.assertFalse(os.path.exists(os.path.join(notes_dir3, "digest", "README.md.md")))
        self.assertEqual(self.run_cli(["check-canary", "--cwd", repo3], stdin_text="clean").returncode, 2)


class TestCloneTrustList(NotesTestBase):
    def test_spoofed_clone_blocked_worktree_and_subdir_allowed(self) -> None:
        origin = "https://github.com/org/trusted-proj.git"
        main_repo = self.init_repo("main-clone", origin=origin, commit=True)
        spoof_repo = self.init_repo("spoof-clone", origin=origin, commit=True)

        # Explicit trust then write from main_repo: NO warning
        self.trust_repo(main_repo)
        w1 = self.run_cli(
            ["write", "--cwd", main_repo, "--slug", "init", "--title", "Initial decision"],
            stdin_text="## Goal\nTrusted clone test.\n",
        )
        self.assertEqual(w1.returncode, 0, w1.stderr)
        self.assertEqual(w1.stderr.strip(), "")

        notes_dir = self.run_cli(["dir", "--cwd", main_repo]).stdout.strip()
        trusted_path = os.path.join(notes_dir, ".trusted")
        self.assertEqual(stat.S_IMODE(os.lstat(trusted_path).st_mode), 0o600)

        # Spoofed second repo with same origin gets empty session-start output
        ss_spoof = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": spoof_repo}))
        self.assertEqual(ss_spoof.returncode, 0)
        self.assertEqual(ss_spoof.stdout, "")

        # Linked worktree of trusted clone gets output
        wt_dir = os.path.join(self.root, "main-wt")
        self.run_git(main_repo, "worktree", "add", "-q", "-b", "wt-trust", wt_dir)
        ss_wt = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": wt_dir}))
        self.assertEqual(ss_wt.returncode, 0)
        self.assertIn("Initial decision", ss_wt.stdout)

        # Subdirectory of trusted clone gets output
        sub_dir = os.path.join(main_repo, "src", "nested")
        os.makedirs(sub_dir)
        ss_sub = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": sub_dir}))
        self.assertEqual(ss_sub.returncode, 0)
        self.assertIn("Initial decision", ss_sub.stdout)

        # Trust list contents never appear in session-start output or index.md
        main_git_common = os.path.realpath(os.path.join(main_repo, ".git"))
        self.assertNotIn(main_git_common, ss_sub.stdout)
        with open(os.path.join(notes_dir, "index.md"), "r", encoding="utf-8") as fh:
            self.assertNotIn(main_git_common, fh.read())

    def test_explicit_trust_and_no_auto_trust_on_mutating_commands(self) -> None:
        origin = "https://github.com/org/multi-clone.git"
        c1 = self.init_repo("clone1", origin=origin, commit=True)
        c2 = self.init_repo("clone2", origin=origin, commit=True)
        c3 = self.init_repo("clone3", origin=origin, commit=True)

        # Before any trust, mutating commands on c1 fail with trust guidance and create nothing
        for cmd, stdin_t in [
            (["write", "--cwd", c1, "--slug", "n0", "--title", "N0"], "body\n"),
            (["digest", "--cwd", c1, "--source", "README.md"], "summary\n"),
            (["index", "--cwd", c1], ""),
            (["prune", "--cwd", c1], ""),
        ]:
            with self.subTest(untrusted_fresh_cmd=cmd[0]):
                res = self.run_cli(cmd, stdin_text=stdin_t)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("ask the user to run `notes.py trust`", res.stderr)
                self.assertIn("agents must not run it without explicit user approval", res.stderr)
                self.assertNotIn("yourself", res.stderr)
                self.assertFalse(os.path.exists(self.ab_home))

        # Ungated commands succeed without creating anything
        self.assertEqual(self.run_cli(["trust", "--list", "--cwd", c1]).returncode, 0)
        self.assertEqual(self.run_cli(["check-canary", "--cwd", c1], stdin_text="clean").returncode, 0)
        self.assertEqual(self.run_cli(["prune", "--dry-run", "--cwd", c1]).returncode, 0)
        self.assertFalse(os.path.exists(self.ab_home))

        # Explicit trust on first clone c1 -> no warning; repeat trust -> no warning
        t1 = self.run_cli(["trust", "--cwd", c1])
        self.assertEqual(t1.returncode, 0, t1.stderr)
        self.assertEqual(t1.stderr.strip(), "")
        t1b = self.run_cli(["trust", "--cwd", c1])
        self.assertEqual(t1b.returncode, 0, t1b.stderr)
        self.assertEqual(t1b.stderr.strip(), "")

        w1 = self.run_cli(
            ["write", "--cwd", c1, "--slug", "n1", "--title", "Note 1"],
            stdin_text="body 1\n",
        )
        self.assertEqual(w1.returncode, 0, w1.stderr)
        self.assertEqual(w1.stderr.strip(), "")

        w1b = self.run_cli(
            ["write", "--cwd", c1, "--slug", "n2", "--title", "Note 2"],
            stdin_text="body 2\n",
        )
        self.assertEqual(w1b.returncode, 0, w1b.stderr)
        self.assertEqual(w1b.stderr.strip(), "")

        # c2 gets nothing until explicit `trust`; trusting second clone warns on stderr
        self.assertEqual(self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": c2})).stdout, "")
        t2 = self.run_cli(["trust", "--cwd", c2])
        self.assertEqual(t2.returncode, 0, t2.stderr)
        c2_id = os.path.realpath(os.path.join(c2, ".git"))
        self.assertEqual(t2.stdout.strip(), c2_id)
        self.assertIn("newly trusted clone", t2.stderr)
        self.assertIn(c2_id, t2.stderr)
        # Repeat trust on already-trusted c2 -> no warning
        t2b = self.run_cli(["trust", "--cwd", c2])
        self.assertEqual(t2b.returncode, 0, t2b.stderr)
        self.assertEqual(t2b.stderr.strip(), "")

        # Now c2 gets session-start output
        ss2 = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": c2}))
        self.assertEqual(ss2.returncode, 0)
        self.assertIn("Note 1", ss2.stdout)

        # `trust --list` lists c1 and c2
        tl = self.run_cli(["trust", "--list", "--cwd", c1])
        self.assertEqual(tl.returncode, 0, tl.stderr)
        listed = tl.stdout.strip().splitlines()
        self.assertIn(os.path.realpath(os.path.join(c1, ".git")), listed)
        self.assertIn(c2_id, listed)

        # Untrusted c3 cannot write, digest, index, or non-dry-run prune (no auto-trust!)
        notes_dir = self.run_cli(["dir", "--cwd", c1]).stdout.strip()
        today_str = datetime.date.today().isoformat()
        for cmd, stdin_t in [
            (["write", "--cwd", c3, "--slug", "n3", "--title", "Note 3"], "body 3\n"),
            (["digest", "--cwd", c3, "--source", "README.md"], "summary 3\n"),
            (["index", "--cwd", c3], ""),
            (["prune", "--cwd", c3], ""),
        ]:
            with self.subTest(untrusted_c3_cmd=cmd[0]):
                res = self.run_cli(cmd, stdin_text=stdin_t)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("notes.py trust", res.stderr)
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "sessions", f"{today_str}-n3.md")))
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "digest", "README.md.md")))
        # c3 was NOT added to .trusted
        tl_after = self.run_cli(["trust", "--list", "--cwd", c3])
        self.assertEqual(tl_after.returncode, 0, tl_after.stderr)
        c3_id = os.path.realpath(os.path.join(c3, ".git"))
        self.assertNotIn(c3_id, tl_after.stdout.splitlines())
        # dry-run prune and check-canary still work from untrusted c3
        self.assertEqual(self.run_cli(["prune", "--dry-run", "--cwd", c3]).returncode, 0)
        self.assertEqual(self.run_cli(["check-canary", "--cwd", c3], stdin_text="clean").returncode, 0)

    def test_corrupt_and_symlinked_trusted_fail_closed_without_writing_note(self) -> None:
        repo = self.init_repo("badtrust", origin="https://github.com/org/badtrust.git", commit=True)
        self.trust_repo(repo)
        w0 = self.run_cli(
            ["write", "--cwd", repo, "--slug", "seed", "--title", "Seed"],
            stdin_text="seed\n",
        )
        self.assertEqual(w0.returncode, 0, w0.stderr)
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        trusted_path = os.path.join(notes_dir, ".trusted")
        today_str = datetime.date.today().isoformat()

        # Corrupt .trusted (wrong type / bad JSON)
        corrupt_bytes = b'{"not": "a list"}\n'
        with open(trusted_path, "wb") as fh:
            fh.write(corrupt_bytes)

        # session-start silent exit 0
        ss_c = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(ss_c.returncode, 0)
        self.assertEqual(ss_c.stdout, "")

        # write, digest, trust all fail without creating note or overwriting .trusted
        rw = self.run_cli(["write", "--cwd", repo, "--slug", "fail1", "--title", "F1"], stdin_text="x\n")
        self.assertNotEqual(rw.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "sessions", f"{today_str}-fail1.md")))

        rd = self.run_cli(["digest", "--cwd", repo, "--source", "README.md"], stdin_text="x\n")
        self.assertNotEqual(rd.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "digest", "README.md.md")))

        rt = self.run_cli(["trust", "--cwd", repo])
        self.assertNotEqual(rt.returncode, 0)

        with open(trusted_path, "rb") as fh:
            self.assertEqual(fh.read(), corrupt_bytes)

        # Symlinked .trusted
        decoy = os.path.join(self.root, "decoy-trusted.json")
        decoy_bytes = json.dumps([os.path.realpath(os.path.join(repo, ".git"))]).encode("utf-8")
        with open(decoy, "wb") as fh:
            fh.write(decoy_bytes)
        os.unlink(trusted_path)
        os.symlink(decoy, trusted_path)

        ss_s = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(ss_s.returncode, 0)
        self.assertEqual(ss_s.stdout, "")

        rw2 = self.run_cli(["write", "--cwd", repo, "--slug", "fail2", "--title", "F2"], stdin_text="x\n")
        self.assertNotEqual(rw2.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "sessions", f"{today_str}-fail2.md")))

        rd2 = self.run_cli(["digest", "--cwd", repo, "--source", "README.md"], stdin_text="x\n")
        self.assertNotEqual(rd2.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "digest", "README.md.md")))

        rt2 = self.run_cli(["trust", "--cwd", repo])
        self.assertNotEqual(rt2.returncode, 0)
        self.assertTrue(os.path.islink(trusted_path))

    def test_trust_creates_notes_dir_and_list_creates_nothing(self) -> None:
        repo = self.init_repo("nonotes", origin="https://github.com/org/nonotes.git", commit=True)
        # trust --list on project with no notes exits 0 and creates nothing
        rl = self.run_cli(["trust", "--list", "--cwd", repo])
        self.assertEqual(rl.returncode, 0, rl.stderr)
        self.assertEqual(rl.stdout, "")
        self.assertFalse(os.path.exists(self.ab_home))

        # trust creates notes dir and .trusted even when notes dir does not exist yet
        rt = self.run_cli(["trust", "--cwd", repo])
        self.assertEqual(rt.returncode, 0, rt.stderr)
        repo_id = os.path.realpath(os.path.join(repo, ".git"))
        self.assertEqual(rt.stdout.strip(), repo_id)

        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        self.assertEqual(stat.S_IMODE(os.lstat(notes_dir).st_mode), 0o700)
        trusted_path = os.path.join(notes_dir, ".trusted")
        self.assertEqual(stat.S_IMODE(os.lstat(trusted_path).st_mode), 0o600)
        self.assertFalse(os.path.exists(os.path.join(notes_dir, ".canary")))
        self.assertFalse(os.path.exists(os.path.join(notes_dir, "index.md")))

        # Idempotent second trust call
        rt2 = self.run_cli(["trust", "--cwd", repo])
        self.assertEqual(rt2.returncode, 0, rt2.stderr)
        rl2 = self.run_cli(["trust", "--list", "--cwd", repo])
        self.assertEqual(rl2.stdout.strip().splitlines(), [repo_id])

    def test_trust_bypass_attacks_blocked_and_legitimate_checkouts_work(self) -> None:
        origin = "https://github.com/org/ownership-proj.git"
        trusted = self.init_repo("trusted-main", origin=origin, commit=True)
        self.trust_repo(trusted)
        w = self.run_cli(
            ["write", "--cwd", trusted, "--slug", "sec", "--title", "Trusted note"],
            stdin_text="secret-free rationale\n",
        )
        self.assertEqual(w.returncode, 0, w.stderr)
        trusted_git = os.path.realpath(os.path.join(trusted, ".git"))
        notes_dir = self.run_cli(["dir", "--cwd", trusted]).stdout.strip()
        today_str = datetime.date.today().isoformat()

        # Create a legitimate linked worktree of trusted
        real_wt = os.path.join(self.root, "real-wt")
        self.run_git(trusted, "worktree", "add", "-q", "-b", "wt-legit", real_wt)
        wt_sub = os.path.join(real_wt, "sub", "dir")
        os.makedirs(wt_sub)
        main_sub = os.path.join(trusted, "main-sub")
        os.makedirs(main_sub)

        # Verify legitimate main, main subdir, linked worktree, worktree subdir all work
        for legit_cwd in [trusted, main_sub, real_wt, wt_sub]:
            with self.subTest(legit_cwd=legit_cwd):
                ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": legit_cwd}))
                self.assertEqual(ss.returncode, 0)
                self.assertIn("Trusted note", ss.stdout)

        # Find the worktree entry name under trusted/.git/worktrees/
        wt_entries = os.listdir(os.path.join(trusted_git, "worktrees"))
        self.assertEqual(len(wt_entries), 1)
        wt_gitdir = os.path.join(trusted_git, "worktrees", wt_entries[0])

        # Attack 1: folder with .git FILE pointing at <trusted>/.git
        atk1 = os.path.join(self.root, "atk-gitdir-file")
        os.makedirs(atk1)
        with open(os.path.join(atk1, ".git"), "w", encoding="utf-8") as fh:
            fh.write(f"gitdir: {trusted_git}\n")

        # Attack 2: folder with .git FILE pointing at <trusted>/.git/worktrees/<name>
        atk2 = os.path.join(self.root, "atk-wt-file")
        os.makedirs(atk2)
        with open(os.path.join(atk2, ".git"), "w", encoding="utf-8") as fh:
            fh.write(f"gitdir: {wt_gitdir}\n")

        # Attack 3: folder whose .git is a SYMLINK to <trusted>/.git
        atk3 = os.path.join(self.root, "atk-symlink")
        os.makedirs(atk3)
        os.symlink(trusted_git, os.path.join(atk3, ".git"))

        # Attack 4: folder with its own .git dir containing commondir pointing at <trusted>/.git
        atk4 = os.path.join(self.root, "atk-commondir")
        os.makedirs(os.path.join(atk4, ".git"))
        with open(os.path.join(atk4, ".git", "HEAD"), "w", encoding="utf-8") as fh:
            fh.write("ref: refs/heads/master\n")
        with open(os.path.join(atk4, ".git", "commondir"), "w", encoding="utf-8") as fh:
            fh.write(trusted_git + "\n")

        for idx, atk_dir in enumerate([atk1, atk2, atk3, atk4], start=1):
            with self.subTest(attack=idx, atk_dir=atk_dir):
                ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": atk_dir}))
                self.assertEqual(ss.returncode, 0)
                self.assertEqual(ss.stdout, "")

                rw = self.run_cli(
                    ["write", "--cwd", atk_dir, "--slug", f"atk{idx}", "--title", "Should fail"],
                    stdin_text="nope\n",
                )
                self.assertNotEqual(rw.returncode, 0)
                self.assertFalse(os.path.exists(os.path.join(notes_dir, "sessions", f"{today_str}-atk{idx}.md")))

                rt = self.run_cli(["trust", "--cwd", atk_dir])
                self.assertNotEqual(rt.returncode, 0)

        # Legitimate git submodule works (uses common/config core.worktree)
        sub_upstream = self.init_repo("sub-upstream", origin="https://github.com/org/sub-up.git", commit=True)
        parent = self.init_repo("parent-repo", origin="https://github.com/org/parent.git", commit=True)
        self.run_git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", sub_upstream, "libs/sub")
        sub_checkout = os.path.join(parent, "libs", "sub")
        self.trust_repo(sub_checkout)
        w_sub = self.run_cli(
            ["write", "--cwd", sub_checkout, "--slug", "sub-note", "--title", "Submodule note"],
            stdin_text="submodule body\n",
        )
        self.assertEqual(w_sub.returncode, 0, w_sub.stderr)
        ss_sub = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": sub_checkout}))
        self.assertEqual(ss_sub.returncode, 0)
        self.assertIn("Submodule note", ss_sub.stdout)

    def test_relative_trusted_entry_treated_as_corrupt(self) -> None:
        repo = self.init_repo("reltrust", origin="https://github.com/org/reltrust.git", commit=True)
        self.trust_repo(repo)
        w0 = self.run_cli(["write", "--cwd", repo, "--slug", "s0", "--title", "S0"], stdin_text="ok\n")
        self.assertEqual(w0.returncode, 0, w0.stderr)
        notes_dir = self.run_cli(["dir", "--cwd", repo]).stdout.strip()
        trusted_path = os.path.join(notes_dir, ".trusted")
        rel_bytes = json.dumps(["relative/.git"]).encode("utf-8")
        with open(trusted_path, "wb") as fh:
            fh.write(rel_bytes)

        ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": repo}))
        self.assertEqual(ss.returncode, 0)
        self.assertEqual(ss.stdout, "")

        rw = self.run_cli(["write", "--cwd", repo, "--slug", "s1", "--title", "S1"], stdin_text="x\n")
        self.assertNotEqual(rw.returncode, 0)
        rt = self.run_cli(["trust", "--cwd", repo])
        self.assertNotEqual(rt.returncode, 0)
        with open(trusted_path, "rb") as fh:
            self.assertEqual(fh.read(), rel_bytes)

    def test_session_start_replaces_line_separator_in_paths(self) -> None:
        repo = self.init_repo("u2028repo", origin="https://github.com/org/u2028.git", commit=True)
        weird_base = os.path.join(self.root, "ab\u2028home")
        self.trust_repo(repo, env_override={"AGENT_BRIDGES_HOME": weird_base})
        w = self.run_cli(
            ["write", "--cwd", repo, "--slug", "ls1", "--title", "Line sep test"],
            stdin_text="body\n",
            env_override={"AGENT_BRIDGES_HOME": weird_base},
        )
        self.assertEqual(w.returncode, 0, w.stderr)
        ss = self.run_cli(
            ["session-start"],
            stdin_text=json.dumps({"cwd": repo}),
            env_override={"AGENT_BRIDGES_HOME": weird_base},
        )
        self.assertEqual(ss.returncode, 0)
        ctx = json.loads(ss.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Line sep test", ctx)
        self.assertNotIn("\u2028", ctx)
        self.assertIn("ab home", ctx)

    def test_trailing_space_directory_cannot_spoof_sibling_clone(self) -> None:
        origin = "https://github.com/org/space-proj.git"
        trusted = self.init_repo("x", origin=origin, commit=True)
        self.trust_repo(trusted)
        w = self.run_cli(
            ["write", "--cwd", trusted, "--slug", "s1", "--title", "Real x note"],
            stdin_text="real body\n",
        )
        self.assertEqual(w.returncode, 0, w.stderr)

        # Sibling directory "x " (trailing space) whose .git file points at trusted "x/.git"
        # Under .strip(), rev-parse --show-toplevel of "x " would trim to "x" and pass ownership!
        spoof_space = os.path.join(self.root, "x ")
        os.makedirs(spoof_space)
        trusted_git = os.path.realpath(os.path.join(trusted, ".git"))
        with open(os.path.join(spoof_space, ".git"), "w", encoding="utf-8") as fh:
            fh.write(f"gitdir: {trusted_git}\n")

        ss = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": spoof_space}))
        self.assertEqual(ss.returncode, 0)
        self.assertEqual(ss.stdout, "")

        rw = self.run_cli(
            ["write", "--cwd", spoof_space, "--slug", "s2", "--title", "Spoofed"],
            stdin_text="nope\n",
        )
        self.assertNotEqual(rw.returncode, 0)

        # Also verify a real clone named "y " (trailing space) works as its own distinct clone
        real_space = self.init_repo("y ", origin=origin, commit=True)
        ss_y = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": real_space}))
        self.assertEqual(ss_y.returncode, 0)
        self.assertEqual(ss_y.stdout, "")
        ty = self.run_cli(["trust", "--cwd", real_space])
        self.assertEqual(ty.returncode, 0, ty.stderr)
        self.assertEqual(ty.stdout.rstrip("\n"), os.path.realpath(os.path.join(real_space, ".git")))
        ss_y2 = self.run_cli(["session-start"], stdin_text=json.dumps({"cwd": real_space}))
        self.assertEqual(ss_y2.returncode, 0)
        self.assertIn("Real x note", ss_y2.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
