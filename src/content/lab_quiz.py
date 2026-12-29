"""Numeric diagram exercises. Only the server holds the full experiment until grading."""
from decimal import Decimal
import json
import random
import re

from typing import get_args

from src.content.widget_generator import render_lab
from src.protocol.session import LabTopic, WidgetSpec

TOPICS = get_args(LabTopic)
# Only transfer between relations expressible as a scaled product.
RELATIONS = {
    "wave": "波速 = 频率 × 波长", "sales": "销售额 = 单价 × 销量",
    "solution": "溶质质量 = 溶液质量 × 质量分数",
    "map_scale": "实地距离 = 图上距离 × 比例尺分母（统一单位）",
}

# First factor, second factor, result, units and divisor.
PRODUCTS = {
    "solution": ("mass", "percent", "溶液质量", "质量分数", "溶质质量", "g", "%", "g", 100),
    "wave": ("frequency", "wavelength", "频率", "波长", "波速", "Hz", "m", "m/s", 1),
    "sales": ("price", "quantity", "单价", "销量", "销售额", "元/件", "件", "元", 1),
}


def sample(kind, previous=None):
    rng = random.SystemRandom()
    while True:
        if kind == "ohm":
            resistance = rng.choice([4, 5, 8, 10, 12, 16, 20])
            voltage = rng.choice([i for i in range(1, 25) if 1000*i % resistance == 0])
            config = dict(kind=kind, resistance=resistance, voltage=voltage)
        elif kind == "perimeter":
            width, height = rng.sample(range(2, 11), 2)
            config = dict(kind=kind, width=min(width, height), perimeter=2*(width+height))
        elif kind == "map_scale":
            config = dict(kind=kind, denominator=rng.randint(2, 80)*10000, distance=rng.randint(2, 10))
        elif kind == "solution":
            config = dict(kind=kind, mass=rng.randint(6, 50)*10, percent=rng.randint(2, 50))
        elif kind == "wave":
            config = dict(kind=kind, frequency=rng.randint(2, 20), wavelength=rng.randint(2, 10))
        elif kind == "sales":
            config = dict(kind=kind, price=rng.randint(2, 50), quantity=rng.randint(2, 20))
        elif kind == "binary":
            config = dict(kind=kind, number=rng.randint(2, 254))
        else:
            raise ValueError("unknown topic")
        if config != previous:
            return config


def task(c, inverse):
    """Return diagram labels, target, exact solution and worked explanation."""
    if c["kind"] == "ohm":
        u, r = c["voltage"], c["resistance"]
        i = Decimal(u)/r
        if inverse:
            return [f"{u} V", "? Ω", f"{i} A"], "电阻是多少 Ω？", r, f"R = U ÷ I = {u} ÷ {i} = {r} Ω"
        return [f"{u} V", f"{r} Ω", "? A"], "通过电阻的电流是多少 A？", i, f"I = U ÷ R = {u} ÷ {r} = {i} A"
    if c["kind"] == "perimeter":
        w, p = c["width"], c["perimeter"]
        h = p//2 - w
        if inverse:
            return [f"周长 {p} cm", f"长 {h} cm", "宽 ? cm"], "矩形的宽是多少 cm？", w, f"宽 = {p} ÷ 2 − {h} = {w} cm"
        return [f"周长 {p} cm", f"长 {h} cm", f"宽 {w} cm"], "面积是多少 cm²？", w*h, f"长 × 宽 = {h} × {w} = {h*w} cm²"
    if c["kind"] == "map_scale":
        n, d = c["denominator"], c["distance"]
        km = Decimal(n*d)/100000
        if inverse:
            return [f"图上 {d} cm", "1 : ?", f"实地 {km} km"], "比例尺 1 : N 中的 N 是多少？", n, f"先换成厘米，{km} × 100000 ÷ {d} = {n}"
        return [f"图上 {d} cm", f"1 : {n}", "实地 ? km"], "实地距离是多少 km？", km, f"{d} × {n} ÷ 100000 = {km} km"
    if c["kind"] in PRODUCTS:
        first, second, a, b, target, ua, ub, unit, divisor = PRODUCTS[c["kind"]]
        x, y = c[first], c[second]
        result = Decimal(x * y) / divisor
        if inverse:
            factor = " × 100" if divisor == 100 else ""
            return ([f"{x} {ua}", f"? {ub}", f"{result} {unit}"], f"{b}是多少（{ub}）？", y,
                    f"{b}的数值 = {result} ÷ {x}{factor} = {y}（{ub}）")
        factor = " ÷ 100" if divisor == 100 else ""
        return ([f"{x} {ua}", f"{y} {ub}", f"? {unit}"], f"{target}是多少（{unit}）？", result,
                f"{target} = {a} × {b} = {x} × {y}{factor} = {result} {unit}")
    n = c["number"]
    bits = f"{n:08b}"
    terms = " + ".join(str(2**(7-i)) for i, b in enumerate(bits) if b == "1")
    if inverse:
        return [str(n), "????????"], "写出对应的八位二进制数（含前导零）。", bits, f"{n} = {terms}，对应 {bits}"
    return ["?", bits], "对应的无符号十进制整数是多少？", n, f"将亮起的位权相加，{terms} = {n}"


def evaluate(config, inverse, value):
    expected = task(config, inverse)[2]
    if isinstance(expected, str):
        if not re.fullmatch("[01]{8}", value):
            raise ValueError("请填写八位 0 或 1")
        return value == expected
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", value):
        raise ValueError("请填写非负数字，不带单位")
    return Decimal(value) == expected


def view(row):
    config = json.loads(row["config"])
    labels, question, answer, explanation = task(config, row["inverse"])
    result = dict(id=row["id"], kind=config["kind"], inverse=bool(row["inverse"]),
                  labels=labels, question=question)
    if row.get("bridge"):
        result["bridge"] = json.loads(row["bridge"])
    if row.get("binding"):
        result["concept"] = json.loads(row["binding"])["concept"]
    if row["response"] is not None:
        if row.get("bridge"):
            source = result["bridge"]["source"]
            result["connection"] = (f"原题：{RELATIONS[source]}。本题：{RELATIONS[config['kind']]}。"
                                    "两者都可以先统一单位，再用乘积除以已知因数求另一个因数。")
        widget = WidgetSpec(kind="explorable", lab=config)
        result.update(response=row["response"], correct=bool(row["correct"]), answer=str(answer),
                      explanation=explanation, html=render_lab(widget))
    return result


def bindings(course, store):
    """A topic must identify one concept. Explicit assignments override inferred widgets."""
    explicit, inferred = {}, {}
    for lesson in course.all_sessions():
        binding = json.dumps(dict(sid=lesson.session_id, concept=lesson.core_concept), ensure_ascii=False)
        for topic in lesson.lab_topics:
            explicit.setdefault(topic, set()).add(binding)
        try:
            script = store.get_script(course.course_id, lesson.session_id)
        except (OSError, ValueError):
            # A broken script may hide a second match. Only trust explicit assignments.
            inferred = None
            continue
        if script and inferred is not None:
            for entry in [*script.steps, *script.exercises]:
                if entry.widget and entry.widget.lab:
                    inferred.setdefault(entry.widget.lab.kind, set()).add(binding)
    candidates = {**(inferred or {}), **explicit}
    return {topic: next(iter(values)) for topic, values in candidates.items() if len(values) == 1}


def credit(db, store, row):
    """Retryable projection of the immutable first answer, never a client-supplied score."""
    if not row["binding"]:
        return
    course = store.get_course(row["course_id"])
    if not course or bindings(course, store).get(row["kind"]) != row["binding"]:
        return
    from src.content.mastery import record
    sid = json.loads(row["binding"])["sid"]
    record(db, row["course_id"], sid, "interactive", bool(row["correct"]),
           learner_id=row["learner_id"], response_id=f"lab:{row['id']}",
           detail=f"lab {row['kind']} {'inverse' if row['inverse'] else 'forward'} #{row['id']}")


def progress(db, learner, course, store):
    rows = db.lab_results(learner, course.course_id)
    current = bindings(course, store) if any(r["binding"] for r in rows) else {}
    result = {}
    for row in rows:
        if row["binding"] and row["binding"] != current.get(row["kind"]):
            continue
        target = json.loads(row["binding"]) if row["binding"] else {}
        # Pre-link practice still counts toward totals, never toward lesson credit.
        # Rows are newest first. Only the latest answer determines correction status.
        key = row["kind"], row["inverse"]
        item = result.setdefault(key, dict(
            id=row["id"], kind=row["kind"], inverse=bool(row["inverse"]),
            sid=target.get("sid"), concept=target.get("concept"),
            correct=bool(row["correct"]), attempts=0, hits=0, mistake=None))
        item["attempts"] += row["attempts"]
        item["hits"] += row["hits"]
        if row["mistake"] and row["mistake"] > (item["mistake"] or 0):
            item["mistake"] = row["mistake"]
    return list(result.values())
