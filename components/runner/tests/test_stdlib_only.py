import ast
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "sayori_runner"


def imported_modules(path: Path) -> set[str]:
    """Top-level names of every absolute import in the file (anywhere, not only at the top)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


class StdlibOnlyTest(unittest.TestCase):
    def test_package_imports_only_the_standard_library(self) -> None:
        files = sorted(PACKAGE.rglob("*.py"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(file=path.name):
                outside = imported_modules(path) - set(sys.stdlib_module_names) - {"sayori_runner"}
                self.assertEqual(outside, set())

    def test_no_dynamic_imports(self) -> None:
        for path in sorted(PACKAGE.rglob("*.py")):
            with self.subTest(file=path.name):
                source = path.read_text(encoding="utf-8")
                self.assertNotIn("importlib", source)
                self.assertNotIn("__import__", source)

    def test_pyproject_declares_no_dependencies(self) -> None:
        text = (PACKAGE.parent / "pyproject.toml").read_text(encoding="utf-8")
        self.assertNotIn("dependencies", text.replace("依存", ""))


if __name__ == "__main__":
    unittest.main()
