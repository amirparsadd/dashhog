"""Compile Django read queries into fixed PostgreSQL statements and ordered binds."""
import ast
import re
from dataclasses import dataclass

from scalars import Unsupported, require, literal


def identifier(value):
    require(isinstance(value, str) and re.fullmatch("[a-z_][a-z0-9_]*", value), "identifier")
    return '"' + value + '"'


def model_fields(cls):
    fields = {}
    for stmt in cls.body:
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or not isinstance(stmt.value, ast.Call):
            continue
        target = stmt.target if isinstance(stmt, ast.AnnAssign) else stmt.targets[0]
        if not isinstance(target, ast.Name):
            continue
        field = stmt.value
        kind = ast.unparse(field.func).split(".")[-1]
        relation = kind in ("ForeignKey", "OneToOneField")
        if not relation and (not kind.endswith("Field") or kind == "ManyToManyField"):
            continue
        attr = target.id
        col = attr + "_id" if relation else attr
        for kw in field.keywords:
            if kw.arg == "db_column":
                col = kw.value.value if isinstance(kw.value, ast.Constant) else None
        if isinstance(col, str):
            fields[attr] = col
            if relation:
                fields[attr + "_id"] = col
    return fields


def chain(node):
    calls = []
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        calls.append(node)
        node = node.func.value
    if isinstance(node, ast.Attribute) and node.attr == "objects" and isinstance(node.value, ast.Name):
        return node.value.id, calls[::-1]
    return None, []


@dataclass
class Query:
    sql: str
    binds: list[str]

    def blood(self, name):
        args = ", ".join(f"p{i}: str" for i in range(len(self.binds)))
        values = ", ".join(f"p{i}.clone()" for i in range(len(self.binds)))
        return f"""// Bind order: {', '.join(self.binds)}
priv fn {name}(pg: Postgres, {args}) -> str needs {{ std.sys.Dns, std.sys.Net, std.sys.Poll, std.sys.Random, std.sys.Clock }} fails {{ std.Malformed }} {{
    pg_query(pg, {literal(self.sql)}, [{values}])?
}}"""


def compile_query(node, table, fields, scope="team_id"):
    model, calls = chain(node)
    require(model and calls, "manager")
    where, order, binds = [], [], []
    scoped = False
    ops = {"exact": "=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}

    def column(key):
        require(key in fields, "unknown field " + key)
        return identifier(fields[key])

    def bind(arg):
        require(isinstance(arg, (ast.Name, ast.Attribute, ast.Constant)), "parameter expression")
        if isinstance(arg, ast.Constant):
            require(type(arg.value) in (str, bool, int), "parameter type")
        binds.append(ast.unparse(arg))
        return "$" + str(len(binds))

    for call in calls:
        method = call.func.attr
        if method == "filter":
            require(not call.args, "Q expression")
            for kw in call.keywords:
                require(kw.arg, "dynamic filters")
                key, _, lookup = kw.arg.partition("__")
                col = column(key)
                arg = kw.value
                if lookup == "isnull" or (lookup in ("", "exact") and isinstance(arg, ast.Constant) and arg.value is None):
                    require(isinstance(arg, ast.Constant) and (lookup != "isnull" or type(arg.value) is bool), "isnull")
                    where.append(col + (" IS NOT NULL" if arg.value is False else " IS NULL"))
                elif lookup == "in":
                    require(isinstance(arg, (ast.List, ast.Tuple)) and arg.elts, "dynamic IN")
                    where.append(col + " IN (" + ", ".join(map(bind, arg.elts)) + ")")
                else:
                    require((lookup or "exact") in ops, "lookup " + lookup)
                    where.append(f"{col} {ops[lookup or 'exact']} {bind(arg)}")
                    scoped |= fields[key] == scope and lookup in ("", "exact") and not isinstance(arg, ast.Constant)
        elif method == "order_by":
            require(not call.keywords, "ordering")
            order = []
            for arg in call.args:
                require(isinstance(arg, ast.Constant) and isinstance(arg.value, str), "dynamic ordering")
                order.append(column(arg.value.removeprefix("-")) + (" DESC" if arg.value.startswith("-") else " ASC"))
        elif method in ("exists", "count", "values_list"):
            require(call is calls[-1], "chained projection")
        elif method != "all" or call.args or call.keywords:
            raise Unsupported("method " + method)
    require(scoped, "missing scope")
    source = ' FROM dashhog.' + identifier(table) + " WHERE " + " AND ".join(where)
    end = calls[-1]
    if end.func.attr in ("exists", "count"):
        require(not end.args and not end.keywords, "aggregate arguments")
        sql = "SELECT EXISTS(SELECT 1" + source + ")" if end.func.attr == "exists" else "SELECT count(*)" + source
    elif end.func.attr == "values_list":
        require(len(end.args) == 1 and isinstance(end.args[0], ast.Constant) and isinstance(end.args[0].value, str)
                and len(end.keywords) == 1 and end.keywords[0].arg == "flat"
                and isinstance(end.keywords[0].value, ast.Constant) and end.keywords[0].value.value is True, "projection")
        sql = "SELECT " + column(end.args[0].value) + " AS value" + source
        if order:
            sql += " ORDER BY " + ", ".join(order)
        sql = "SELECT COALESCE(json_agg(value), '[]'::json) FROM (" + sql + ") AS rows"
    else:
        raise Unsupported("unevaluated queryset")
    return Query(sql, binds)
