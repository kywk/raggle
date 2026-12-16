"""Read literal Spring MVC mappings and their declaration annotations."""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

HTTP_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"})
SHORTCUTS = {f"{method.title()}Mapping": method for method in ("GET", "POST", "PUT", "PATCH", "DELETE")}
TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|"""(?:\\[\s\S]|(?!""")[\s\S])*"""'
    r'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|[\w$]+|[^\s]'
)
IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
PATH_VARIABLE = re.compile(r"\{([A-Za-z_][\w.-]*):(?:[^{}]|\{[^{}]*\})+\}")
LITERAL_ROUTE = re.compile(r"/(?:[^\s?#{}*]|\{[A-Za-z_][A-Za-z0-9_.-]*\})*")


@dataclass(frozen=True)
class Annotation:
    name: str
    arguments: list[str]
    offset: int


@dataclass(frozen=True)
class Handler:
    file: str
    line: int
    annotations: frozenset[str]
    method_id: str


@dataclass
class Method:
    owner: str
    name: str
    file: str
    source: str
    start: int
    end: int
    fields: dict[str, str]
    parameters: list[list[str]]
    body: list[re.Match]

    @property
    def identifier(self):
        return f"{self.file}:{self.owner}#{self.name}@{self.start}"


def _after_group(tokens: list[re.Match], start: int, closing: str) -> int:
    opening = tokens[start][0]
    depth = 1
    for index in range(start + 1, len(tokens)):
        token = tokens[index][0]
        depth += (token == opening) - (token == closing)
        if depth == 0:
            return index + 1
    raise ValueError(f"unclosed Java group {opening!r}")


def _declarations(tokens: list[re.Match]):
    """Yield annotations, declaration header tokens, and each declaration's body."""
    annotations = []
    header = []
    parameters = []
    offset = 0
    index = 0
    while index < len(tokens):
        token = tokens[index]
        value = token[0]
        index += 1
        next_value = tokens[index][0] if index < len(tokens) else None
        if value == "@" and next_value != "interface" and IDENTIFIER.fullmatch(next_value or ""):
            name = next_value
            index += 1
            while index + 1 < len(tokens) and tokens[index][0] == ".":
                name = tokens[index + 1][0]
                index += 2
            arguments = []
            if index < len(tokens) and tokens[index][0] == "(":
                end = _after_group(tokens, index, ")")
                arguments = [part[0] for part in tokens[index + 1:end - 1]]
                index = end
            annotations.append(Annotation(name, arguments, token.start()))
        elif value == "(":
            # A method's parameter annotations belong to its parameters.
            end = _after_group(tokens, index - 1, ")")
            parameters = [t[0] for t in tokens[index:end - 1]]
            offset = tokens[index - 2].start()
            index = end
            header.append("()")
        elif value == "{":
            end = _after_group(tokens, index - 1, "}")
            yield annotations, header, tokens[index:end - 1], parameters, offset, tokens[end - 1].end()
            annotations, header = [], []
            index = end
        elif value == ";":
            yield annotations, header, [], parameters, offset, token.end()
            annotations, header = [], []
        else:
            header.append(value)


def _split_arguments(tokens: list[str]):
    start = depth = 0
    for index, token in enumerate(tokens):
        if token == "," and depth == 0:
            yield tokens[start:index]
            start = index + 1
        depth += (token in {"{", "("}) - (token in {"}", ")"})
    if start < len(tokens):
        yield tokens[start:]


def _mapping(annotations: list[Annotation]) -> Annotation | None:
    mappings = [item for item in annotations if item.name == "RequestMapping" or item.name in SHORTCUTS]
    return mappings[0] if len(mappings) == 1 else None


def _mapping_arguments(annotation: Annotation) -> tuple[list[str], frozenset[str]]:
    arguments = {}
    for part in _split_arguments(annotation.arguments):
        if part[1:2] == ["="]:
            arguments[part[0]] = part[2:]
        else:
            arguments["value"] = part

    path = arguments.get("path", arguments.get("value", ['""']))
    if path[:1] == ["{"] and path[-1:] == ["}"]:
        path = path[1:-1]
    literals = list(_split_arguments(path)) if path else [['""']]
    paths = []
    for literal in literals:
        if len(literal) != 1 or not re.fullmatch(r'"[^"\\]*"', literal[0]):
            raise ValueError("Spring mapping requires a literal path")
        route = PATH_VARIABLE.sub(r"{\1}", literal[0][1:-1])
        if "${" in route or (route and not LITERAL_ROUTE.fullmatch("/" + route.lstrip("/"))):
            raise ValueError("Spring mapping path is dynamic or unsupported")
        paths.append(route)

    method = SHORTCUTS.get(annotation.name)
    if method:
        return paths, frozenset({method})
    methods = arguments.get("method", [])
    if methods[:1] == ["{"] and methods[-1:] == ["}"]:
        methods = methods[1:-1]
    names = set()
    for part in _split_arguments(methods):
        name = part[-1]
        if name not in HTTP_METHODS or not (len(part) == 1 or part[-2] == "."):
            raise ValueError("Spring mapping requires a literal HTTP method")
        names.add(name)
    return paths, frozenset(names)


def scan_handlers(root: Path, source_root: Path) -> tuple[dict[tuple[str, str], list[Handler]], list[dict], dict[str, Method]]:
    """Index only source declarations that can be joined by method and route."""
    methods_by_id = {}
    handlers = defaultdict(list)
    gaps = []
    for path in sorted(source_root.rglob("*.java")):
        if not path.resolve().is_relative_to(root):
            continue
        file = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        tokens = [match for match in TOKEN.finditer(source) if not match[0].startswith(("//", "/*"))]
        package = ""
        for annotations, header, body, *_ in _declarations(tokens):
            if header[:1] == ["package"]:
                package = "".join(header[1:]) + "."
            if "class" not in header or not body:
                continue
            class_names = frozenset(item.name for item in annotations)
            controller = bool({"Controller", "RestController"}.intersection(class_names))
            owner = package + header[header.index("class") + 1]
            fields = {}
            for method_annotations, signature, block, params, start, end in _declarations(body):
                declaration = signature[:signature.index("=")] if "=" in signature else signature
                if "()" not in declaration:
                    if len(declaration) >= 2:
                        fields[declaration[-1]] = declaration[-2]
                    continue
                name = declaration[declaration.index("()") - 1]
                method = Method(owner, name, file, source, start, end, fields, list(_split_arguments(params)), block)
                methods_by_id[method.identifier] = method
                mapping = _mapping(method_annotations)
                if not controller or mapping is None:
                    continue
                line = source.count("\n", 0, mapping.offset) + 1
                try:
                    class_mapping = _mapping(annotations)
                    if class_mapping is None and "RequestMapping" in class_names:
                        raise ValueError("ambiguous class-level Spring mapping")
                    prefixes, class_methods = _mapping_arguments(class_mapping) if class_mapping else ([""], frozenset())
                    paths, methods = _mapping_arguments(mapping)
                except ValueError as error:
                    gaps.append({"file": file, "line": line, "reason": str(error)})
                    continue
                handler = Handler(file, line, class_names | {item.name for item in method_annotations}, method.identifier)
                for prefix in prefixes:
                    for suffix in paths:
                        if prefix and suffix:
                            route = "/" + (prefix.rstrip("/") + "/" + suffix.lstrip("/")).lstrip("/")
                        else:
                            route = "/" + (prefix or suffix).lstrip("/")
                        for method in (methods | class_methods) or (HTTP_METHODS - {"OPTIONS"}):
                            if handler not in handlers[method, route]:
                                handlers[method, route].append(handler)
    return handlers, gaps, methods_by_id
