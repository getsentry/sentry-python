import ast
import pathlib
import re
from collections.abc import Iterator

from sentry_conventions.attributes import ATTRIBUTE_METADATA

KNOWN_NON_CONVENTIONS_ATTRIBUTES = {
    "unknown_response": "cohere; not in sentry-conventions",
}

# Session attributes are release health data, not span, log or metric attributes.
IGNORED_MODULES = {"sentry_sdk/session.py"}

# Functions that take an attribute key, and the position of the key argument.
KEY_ARGUMENT_POSITIONS = {
    "set_attribute": 0,  # spans, scopes and sentry_sdk.set_attribute
    "set_data_normalized": 1,  # sentry_sdk.ai.utils
}

# Dicts holding attributes are recognized by their name, e.g. attrs, span_attributes
# or self._attributes.
ATTRIBUTES_DICT_NAME = re.compile(r"(attributes|attrs)\W*$")


class AttributeKeyVisitor(ast.NodeVisitor):
    # (filename, line, column) -> the key as written
    unknown_keys: dict[tuple[str, int, int], str] = {}

    def __init__(self, filename: pathlib.Path) -> None:
        self.filename = filename
        self.conventions_names: set[str] = set()

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        # from sentry_conventions.attributes import ATTRIBUTE
        if node.module and node.module.startswith("sentry_conventions"):
            self.conventions_names.update(
                alias.asname or alias.name for alias in node.names
            )

    def check_key(self, node: ast.expr) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            key = node.value
        elif isinstance(node, ast.JoinedStr):
            # f"http.request.header.{name}" is the key "http.request.header.<key>"
            key = "".join(
                part.value
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
                else "<key>"
                for part in node.values
            )
        elif isinstance(node, ast.Attribute):
            # A constant has to come from sentry-conventions.
            key = ast.unparse(node)
            if key.split(".")[0] in self.conventions_names:
                return
        else:
            return  # a variable

        if (
            key not in ATTRIBUTE_METADATA
            and key not in KNOWN_NON_CONVENTIONS_ATTRIBUTES
        ):
            location = (str(self.filename), node.lineno, node.col_offset)
            AttributeKeyVisitor.unknown_keys[location] = key

    def check_dict_keys(self, node: ast.expr | None) -> None:
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if key is not None:  # None stands for **other
                    self.check_key(key)
        # {key: ...} | other
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            self.check_dict_keys(node.left)
            self.check_dict_keys(node.right)

    def check_assignment(self, target: ast.expr, value: ast.expr | None) -> None:
        # attributes = {key: ...}
        if isinstance(target, ast.Name) and ATTRIBUTES_DICT_NAME.search(target.id):
            self.check_dict_keys(value)
        # attributes[key] = ...
        elif isinstance(target, ast.Subscript) and ATTRIBUTES_DICT_NAME.search(
            ast.unparse(target.value)
        ):
            self.check_key(target.slice)

    def visit_Call(self, node: ast.Call) -> None:
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))

        # span.set_attribute(key, ...) and set_data_normalized(span, key, ...)
        position = KEY_ARGUMENT_POSITIONS.get(name)
        if position is not None and len(node.args) > position:
            self.check_key(node.args[position])

        # span.set_attributes({key: ...}) and attributes.update({key: ...})
        if node.args and (
            name == "set_attributes"
            or (
                name == "update"
                and isinstance(node.func, ast.Attribute)
                and ATTRIBUTES_DICT_NAME.search(ast.unparse(node.func.value))
            )
        ):
            self.check_dict_keys(node.args[0])

        # start_span(attributes={key: ...})
        for keyword in node.keywords:
            if keyword.arg == "attributes":
                self.check_dict_keys(keyword.value)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self.check_assignment(target, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.check_assignment(node.target, node.value)
        self.generic_visit(node)


def scan_file(module_path: pathlib.Path) -> None:
    source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=module_path)

    AttributeKeyVisitor(module_path).visit(tree)


def walk_package_modules() -> Iterator[pathlib.Path]:
    for p in pathlib.Path("sentry_sdk").rglob("*.py"):
        if p.as_posix() not in IGNORED_MODULES:
            yield p


def format_unknown_keys(unknown_keys: dict[tuple[str, int, int], str]) -> str:
    return "\n".join(
        f"{filename}:{line}: {key}"
        for (filename, line, _), key in sorted(unknown_keys.items())
    )


def main() -> None:
    for module_path in walk_package_modules():
        scan_file(module_path)

    if AttributeKeyVisitor.unknown_keys:
        exc = Exception("Detected attribute keys that are not from sentry-conventions.")
        exc.add_note(
            "Set attributes with the sentry-conventions constants. Add a new "
            "attribute to sentry-conventions first: "
            "https://github.com/getsentry/sentry-conventions"
        )
        exc.add_note(format_unknown_keys(AttributeKeyVisitor.unknown_keys))
        raise exc


if __name__ == "__main__":
    main()
