"""Статические проверки кода бота."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "nigget_finance"


def test_expect_never_gets_kind_keyword():
    """expect(state, "имя", kind=...) падал с TypeError и молча ломал кнопки (переименование, подотчёт)."""
    bad = []
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "expect":
                if any(k.arg == "kind" for k in node.keywords):
                    bad.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not bad, f"expect(..., kind=...) запрещён: {bad}"


def test_every_awaited_input_has_handler():
    """Каждое expect(state, "имя") должно иметь обработчик @on_input("имя")."""
    expected, handled = set(), set()
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and len(node.args) >= 2 and getattr(node.func, "id", None) == "expect":
                if isinstance(node.args[1], ast.Constant):
                    expected.add(node.args[1].value)
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "on_input" and node.args:
                handled.add(node.args[0].value)
    photo_only = {"attach_file"}  # ждём фото — его принимает обработчик фото, а не текста
    assert expected - photo_only <= handled, f"нет обработчика для: {expected - photo_only - handled}"
