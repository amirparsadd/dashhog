import ast
import itertools
import os
import shutil
import string
import subprocess
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import port
from orm import compile_query
from scalars import Unsupported, compile_function


def query(source):
    fields = {k: k for k in ("team_id", "name", "id", "deleted")}
    return compile_query(ast.parse(source, mode="eval").body, "posthog_cohort", fields)


class Compiler(unittest.TestCase):
    def test_scoped_binds(self):
        plan = query("""Cohort.objects.filter(team_id=team).filter(name="O'Brien", deleted=False).count()""")
        self.assertEqual(plan.binds, ["team", '"O\'Brien"', "False"])
        self.assertEqual(plan.sql, 'SELECT count(*) FROM dashhog."posthog_cohort" WHERE "team_id" = $1 AND "name" = $2 AND "deleted" = $3')

    def test_projection(self):
        plan = query("""Cohort.objects.filter(team_id=t, id__in=[1, 2], name__isnull=False).order_by("-id").values_list("name", flat=True)""")
        self.assertIn('SELECT COALESCE(json_agg(value)', plan.sql)
        self.assertIn('IN ($2, $3) AND "name" IS NOT NULL ORDER BY "id" DESC', plan.sql)

    def test_reject(self):
        for suffix in ["filter(id=t).exists()", "filter(team_id=1).exists()", "filter(team_id=t).delete()",
                       "filter(team_id=t,unknown=True).count()", "filter(team_id=t,name__regex=s).exists()",
                       "filter(team_id=t).order_by(key).count()", "filter(team_id=t).values_list('id')",
                       "filter(team_id=t).filter(**kwargs).exists()", "filter(team_id=t).first()"]:
            with self.subTest(suffix=suffix), self.assertRaises(Unsupported):
                query("Cohort.objects." + suffix)
        for body in ["return foo(a)", "return a + 1", "if a == 2: return 1"]:
            with self.assertRaises(Unsupported):
                compile_function(ast.parse("def f(a: int) -> int:\n    " + body).body[0], "f")

    def test_generated(self):
        files = dict(port.sources())
        self.assertEqual(port.TARGET.read_text(), port.reviewed(files, port.schemas(files)))

    def test_native(self):
        compiler = os.environ.get("BLOOD") or shutil.which("blood") or port.ROOT / ".reference/toolchain/blood"
        files = dict(port.sources())
        tree = port.read(("posthog/utils.py", files["posthog/utils.py"]))
        names = {"get_week_start_for_country_code", "_default_event_info_cache_key",
                 "_has_person_email_cache_key", "generate_cache_key_prefix"}
        # Only these reviewed, pinned definitions run, without importing the module.
        tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name in names]
        # Annotation names must resolve on interpreters with eager evaluation.
        helpers = {"__builtins__": {"int": int, "str": str, "bool": bool, "list": list, "dict": dict, "float": float}}
        exec(compile(tree, "posthog/utils.py", "exec"), helpers)
        lines = ['namespace dashhog', 'pub fn main() {}', 'test "pinned helper outputs" {']
        for pair in itertools.product(string.ascii_uppercase, repeat=2):
            country = "".join(pair)
            expected = helpers["get_week_start_for_country_code"](country)
            lines.append(f'    assert utils_get_week_start_for_country_code("{country}") == {expected}')
        for name in sorted(names - {"get_week_start_for_country_code"}):
            for value in (0, 1, 2**32 + 1, 2**63 - 1):
                lines.append(f'    assert utils_{name.lstrip("_")}({value}) == "{helpers[name](value)}"')
        lines.append("}")
        with tempfile.TemporaryDirectory() as tmp:
            for file in ("package.blood", "postgres.blood", port.TARGET.name):
                shutil.copy(port.ROOT / "analytics" / file, tmp)
            env = os.environ.copy()
            db = "port_" + uuid4().hex
            postgres = env.get("PORT_TEST_POSTGRES") == "1"
            if postgres:
                env["DASHHOG_POSTGRES_URL"] = f"postgres://{env['PGUSER']}:{env['PGPASSWORD']}@127.0.0.1:{env['PGPORT']}/{db}"
                lines.append('''test "cohort ownership including soft deletion" {
    provide { std.sys.Host } {
        let pg = postgres_config()?
        let _ = pg_query(pg, "CREATE SCHEMA dashhog; CREATE TABLE dashhog.posthog_cohort(team_id bigint, id bigint, deleted boolean); INSERT INTO dashhog.posthog_cohort VALUES (1,10,false),(1,11,true)", [])?
        assert orm_cohort_exists(pg,"1","10")? == "t"
        assert orm_cohort_exists(pg,"2","10")? == "f"
        assert orm_cohort_exists(pg,"1","11")? == "t"
        assert orm_cohort_exists(pg,"1","12")? == "f"
    }
}''')
                subprocess.run(["createdb", "-h", "127.0.0.1", db], check=True)
            try:
                Path(tmp, "main.blood").write_text("\n".join(lines) + "\n")
                subprocess.run([compiler, "test"], cwd=tmp, env=env, check=True)
            finally:
                if postgres:
                    subprocess.run(["dropdb", "-h", "127.0.0.1", db], check=True)


class Langs(unittest.TestCase):
    def setUp(self):
        try:
            import langs
        except ImportError:
            self.skipTest("tree-sitter venv not installed (see tooling/port/README.md)")
        self.langs = langs

    def extract(self, lang, source):
        root = self.langs.parser(lang).parse(source.encode()).root_node
        self.assertFalse(root.has_error, source)
        return self.langs.extract(lang, root, source.encode())

    def test_rust_ts_go_constants(self):
        cases = [
            ("rust", 'pub const K: &str = "/i/v1";\npub const N: usize = 200;\nfn f() {}\n',
             [["K", 1, "str", "/i/v1"], ["N", 2, "int", 200]]),
            ("typescript", 'export const K = "hello";\nconst b = true;\n',
             [["K", 1, "str", "hello"], ["b", 2, "bool", True]]),
            ("go", 'package x\nconst K = 200\nconst S = "hi"\n',
             [["K", 2, "int", 200], ["S", 3, "str", "hi"]]),
            ("python", 'X = 1\nNAME = "dashhog"\n',
             [["X", 1, "int", 1], ["NAME", 2, "str", "dashhog"]]),
        ]
        for lang, source, expected in cases:
            _, consts = self.extract(lang, source)
            self.assertEqual([c[:4] for c in consts], expected, lang)
            self.assertTrue(all(c[4] == "" for c in consts), consts)
        draft = self.langs.const_draft("rust/x.rs", 1, 1, 0, "K", "str", "/i/v1")
        self.assertTrue(draft.startswith("pub const K_"), draft)
        self.assertIsNone(self.langs.const_draft("rust/x.rs", 1, 1, 0, "K", "str", None))
        self.assertIsNone(self.langs.const_draft("rust/x.rs", 1, 1, 0, "N", "int", 2**64))
        self.assertIsNone(self.langs.const_draft("rust/x.rs", 1, 1, 0, "N", "float", 1.5))
        long_draft = self.langs.const_draft("x.ts", 1, 1, 0, "A" * 300, "int", 64)
        ident = long_draft.split()[2].rstrip(":")
        self.assertLessEqual(len(ident.encode()), 128)

    def test_escapes_and_negatives_are_explicit(self):
        langs = self.langs
        _, consts = self.extract("typescript", 'export const K = "a\\nb";\nconst N = -5;\nconst M = 077;\n')
        by_name = {c[0]: c for c in consts}
        self.assertEqual(by_name["K"][2:5], ["str", None, "escapes/interpolation"])
        self.assertEqual(by_name["N"][3], -5)
        self.assertIn("u64 range", by_name["N"][4])
        self.assertEqual(by_name["M"][3], None)  # legacy octal: never guess
        # every declarator is recorded, including unsupported ones
        self.assertEqual(set(by_name), {"K", "N", "M"})
        kinds = {c[0]: langs.draft_blocker(c[2], c[6], c[0]) for c in consts}
        self.assertIsNotNone(kinds["K"])
        self.assertIsNotNone(kinds["N"])
        _, consts = self.extract("rust", 'pub const M: isize = 42isize;\npub const B: u8 = 0b1010;\n')
        self.assertEqual([c[:4] for c in consts], [["M", 1, "int", 42], ["B", 2, "int", 10]])

    def test_categories(self):
        langs = self.langs
        self.assertEqual(langs.category("frontend/src/index.tsx", "tsx"), "web-retain")
        self.assertEqual(langs.category("products/x/frontend/y.tsx", "tsx"), "web-retain")
        self.assertEqual(langs.category("rust/capture/src/main.rs", "rust"), "blood-target")
        self.assertEqual(langs.category("playwright/e2e/a.spec.ts", "typescript"), "test")
        self.assertEqual(langs.category("x/y.sql", "sql"), "sql-target")
        self.assertEqual(langs.category("README.md", "other"), "other")


if __name__ == "__main__":
    unittest.main()
