import ast
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sync_preview", ROOT / "scripts" / "sync_preview.py")
sync_preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_preview)


def local(parts):
    """The project files that importing this dotted name runs."""
    found = []
    for size in range(1, len(parts) + 1):
        base = ROOT.joinpath(*parts[:size])
        found += [p for p in (base.with_suffix(".py"), base / "__init__.py") if p.is_file()]
    return found


def imported(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield from local(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            package = path.relative_to(ROOT).parts[:-node.level] if node.level else ()
            base = [*package, *(node.module.split(".") if node.module else [])]
            for alias in node.names:
                yield from local([*base, alias.name])


class ManifestTests(unittest.TestCase):
    def test_every_local_module_main_imports_is_copied(self):
        seen, pending = set(), [ROOT / "main.py"]
        while pending:
            path = pending.pop()
            if path not in seen:
                seen.add(path)
                pending.extend(imported(path))
        self.assertGreater(len(seen), 20)  # the walk itself works
        missing = {p.relative_to(ROOT) for p in seen} - set(sync_preview.manifest())
        self.assertEqual(sorted(p.as_posix() for p in missing), [])


if __name__ == "__main__":
    unittest.main()
