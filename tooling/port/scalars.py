"""Conservative Python AST to Blood compiler for independent scalar functions."""
import ast
import json


class Unsupported(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Unsupported(reason)


def literal(value):
    require(isinstance(value, str) and value.isascii() and value.isprintable(), "string encoding")
    return json.dumps(value).replace("$", "$$")


def signature(node, unsigned):
    args = node.args
    require(not node.decorator_list, "decorators")
    require(not (args.defaults or args.kwonlyargs or args.vararg or args.kwarg or args.posonlyargs), "calling convention")
    kinds = {"int": "u64" if unsigned else "i64", "str": "str", "bool": "bool"}

    def kind(annotation):
        require(isinstance(annotation, ast.Name) and annotation.id in kinds, "type annotations")
        return kinds[annotation.id]

    return {arg.arg: kind(arg.annotation) for arg in args.args}, kind(node.returns)


def compile_function(node, name, unsigned=False):
    types, result = signature(node, unsigned)
    names = {key: f"arg{i}" for i, key in enumerate(types)}

    def expr(x):
        if isinstance(x, ast.Name) and x.id in types:
            return names[x.id], types[x.id]
        if isinstance(x, ast.Constant):
            v = x.value
            if type(v) is bool:
                return str(v).lower(), "bool"
            if type(v) is int and 0 <= v < 2**63:
                return str(v), "u64" if unsigned else "i64"
            require(isinstance(v, str), "constant type " + type(v).__name__)
            return literal(v), "str"
        if isinstance(x, ast.JoinedStr):
            parts = []
            for part in x.values:
                if isinstance(part, ast.Constant):
                    parts.append(literal(part.value)[1:-1])
                else:
                    require(part.conversion == -1 and part.format_spec is None and isinstance(part.value, ast.Name), "format")
                    item, kind = expr(part.value)
                    require(kind != "bool", "boolean formatting")
                    parts.append("${" + item + "}")
            return '"' + "".join(parts) + '"', "str"
        if isinstance(x, ast.Compare) and len(x.ops) == 1:
            left, kind = expr(x.left)
            right = x.comparators[0]
            if isinstance(x.ops[0], (ast.In, ast.NotIn)) and isinstance(right, (ast.List, ast.Tuple, ast.Set)):
                require(0 < len(right.elts) <= 128 and isinstance(x.left, ast.Name), "membership")
                terms = []
                for item in right.elts:
                    value, typ = expr(item)
                    require(kind == typ and isinstance(item, ast.Constant), "membership type")
                    terms.append(f"{left} == {value}")
                prefix = "!" if isinstance(x.ops[0], ast.NotIn) else ""
                return prefix + "(" + " || ".join(terms) + ")", "bool"
            value, typ = expr(right)
            require(kind == typ and isinstance(x.ops[0], (ast.Eq, ast.NotEq)), "comparison")
            op = "==" if isinstance(x.ops[0], ast.Eq) else "!="
            return f"({left} {op} {value})", "bool"
        if isinstance(x, ast.BoolOp):
            values = [expr(v) for v in x.values]
            require(all(t == "bool" for _, t in values), "truthiness")
            op = " && " if isinstance(x.op, ast.And) else " || "
            return "(" + op.join(v for v, _ in values) + ")", "bool"
        if isinstance(x, ast.UnaryOp) and isinstance(x.op, ast.Not):
            value, kind = expr(x.operand)
            require(kind == "bool", "truthiness")
            return f"!({value})", "bool"
        raise Unsupported(type(x).__name__)

    def block(body, depth):
        lines = []
        indent = "    " * depth
        done = False
        for stmt in body:
            require(not done, "unreachable code")
            if isinstance(stmt, ast.Return):
                value, typ = expr(stmt.value)
                require(typ == result, "return type")
                if typ == "str" and isinstance(stmt.value, ast.Name):
                    value += ".clone()"
                lines.append(indent + "return " + value)
                done = True
            elif isinstance(stmt, ast.If):
                value, typ = expr(stmt.test)
                require(typ == "bool", "truthiness")
                then, returns = block(stmt.body, depth + 1)
                lines.extend([indent + "if " + value + " {", *then])
                if stmt.orelse:
                    other, also = block(stmt.orelse, depth + 1)
                    lines.extend([indent + "} else {", *other])
                    done = returns and also
                lines.append(indent + "}")
            else:
                raise Unsupported(type(stmt).__name__)
        return lines, done

    lines, done = block(node.body[int(ast.get_docstring(node) is not None):], 1)
    require(done, "implicit None")
    args = ", ".join(f"{names[k]}: {t}" for k, t in types.items())
    return "\n".join([f"priv fn {name}({args}) -> {result} {{", *lines, "}"])
