"""
Stage: SessionOutline + source text -> SessionScript (steps with narration,
boards, decorations, illustration/widget specs, questions).

The LLM writes the *script*; illustrations and widgets are generated in
separate calls so a failed figure never poisons the whole session.

The system prompt encodes what the target product actually looks like
(one handwritten page, telegraphic notes, narration that points at the page,
figures with exact labels, colloquial prediction questions) and ships a
hand-authored exemplar; without those, models produce lecture prose.
"""

from __future__ import annotations

import json
import os
import re
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from src.content.validators import clean_mermaid, sanitize_script
from src.llm.client import LLMClient
from src.protocol.session import (
    Beat,
    BoardSpec, CourseStructure, DecorationSpec, IllustrationSpec, QuestionSpec, RewardSpec, SessionOutline,
    SessionScript, StepSpec, WidgetSpec,
)
from src.tts.spoken_text import to_spoken

EXEMPLAR_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "examples", "authored", "span_session.json")


def _load_exemplar() -> str:
    """Two steps of the hand-authored session, with widget html stripped, as a few-shot example."""
    try:
        with open(EXEMPLAR_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return ""
    steps = []
    for st in data["steps"][:2]:
        st = dict(st)
        if st.get("widget"):
            st["widget"] = {k: v for k, v in st["widget"].items() if k in ("kind", "title", "task", "layout", "params", "controls")}
        steps.append(st)
    return json.dumps({"steps": steps}, ensure_ascii=False, indent=1)


SYNTH_SYSTEM = """你是一名苏格拉底式白板导师，要把一个会话大纲写成"分步的白板教学脚本"。
学生看到的是一页手写风格的笔记：你一边说话，笔记一行行出现，关键处被红笔圈出，旁边有一张示意图或一个可以动手的教具，然后你停下来问学生一个问题。

# 目标画面（必须还原）
- 板书是**电报体笔记**，不是课本段落：一行一个念头，用缩进表示层级，用 → 表示推出。一张板书通常 2~6 行，复杂的推导或对比可以到 8~10 行；再多就拆成两张板书（第二张 layout 用 "newcol"）。
- 讲解**指着板书说**，而且要指到具体位置："看第二行的分母"、"我圈出来的 span"、"右边这张图里红色箭头"、"板书最后一句"。讲解里出现的每个关键词都能在板书或图上找到。指向的说法每步换一种，不要每步都用同一句开头。
- **只能引用本步真实存在的东西**：这一步没有图就不要说"看这张图"，没有教具就不要说"拖滑块"；引用上一步的板书要说"回看上一段的板书"。
- 每一步只讲一个念头，60~110 个汉字，第一人称口语，结尾常常是一个让学生预测的问题。
- 图是**教学示意图**：元素、数量、标注都精确（例如"2×2 网格 4 个连接点 vs 8×8 网格 64 个连接点"），题注一句话。
- 教具是一个**实验**：一张 2D 探针图（函数曲线 + 包络/参考线 + 鼠标滑动的探针 + 实时读数），或带一个滑块的参数图。学生动一下，观察一个量，问题就问这个量。
- 问题的选项是学生会脱口而出的话（"能，多一根总比少一根强"），不是考卷选项（"维度是 2"）。

# 字段规则
0. beat：每步标一个教学动作（教案给了就用教案的），取值 hook / analogy / poe / define / derive / worked_example / contrast / counterexample / apply / recap。不同水平的学生会按 beat 跳过或加深，所以 hook/analogy 不能承载后面必需的定义。每种 beat 的写法：
   - hook：一句让人想往下听的反差或问题，板书只有一行钩子；不下定义。
   - analogy：一个日常隐喻 + 它和概念的一一对应（板书两列对应表或两行）；结尾点破隐喻在哪失效。
   - poe：先让学生猜（question 放在这步末尾，选项是两种直觉），讲解、标题、板书和图只铺垫不揭晓；explanation 给出实际结果与原因，下一步观察验证。
   - define：术语、记号、形状/单位一次说清；板书是定义 + 一个最小例子。
   - derive：一步一个等号，讲解逐行指着板书说"从这一行到下一行做了什么"；decorations 圈出变化的那一项。
   - worked_example：带具体数字走一遍，读数、中间结果都写在板书上；结尾一句"换个数你会算吗"。
   - contrast：表格对比（2~4 列），讲解只说差异所在的那一格。
   - counterexample：一个让规则失效的例子，板书写"为什么失效"。
   - apply：把概念放回真实场景（工程/生活），一句话说清它决定了什么。
   - recap：3 条以内要点，回扣钩子；最后一步不提问、带 reward。
1. spoken_text：**不要 LaTeX、不要 Markdown**，公式口语化（"c1 乘 v1 加 c2 乘 v2"）。
2. boards：markdown 用嵌套列表表达缩进层级；可用 KaTeX（$...$）；加粗表示重点词。**对比类内容用 markdown 表格**（2~4 列、2~5 行，单元格里是短语，不是句子），并可用 decorations 高亮某个单元格里的短语。每张板书的 title 是这块内容的小标题（另起一列的板书 title 会被当作分栏大标题显示）。第一步的第一张板书是本节的一句话钩子（≤ 20 字，title 留空）。第一张 layout 用 "follow"；需要另起一列时用 "newcol"。
   板书里如果放代码：用 ``` 代码块，代码里的字符串一律用**单引号**，并且 JSON 字符串内的双引号必须写成 \\"。
3. decorations：snippet 必须**逐字**出现在该板书 markdown 里（可以是 LaTeX 源码，也可以是中文短语）；trigger_phrase 必须逐字出现在 spoken_text 里。每步 0~2 个。可用 kind：`circle`（红圈）、`highlight`（黄底）、`spotlight`（聚光灯：调暗全页只留该对象）——spotlight 每节课**至多 1 次**，只用在全场最关键的一个对象上，且必须配 trigger_phrase。
4. illustration：整个会话 1~2 张。kind 默认 "svg"，brief 写清元素、数量、标注文字、左右对比；只有纯场景隐喻（没有精确结构）才用 "image"。caption 一句话。
5. widget：整个会话最多 1 个，而且**必须直接演示本步板书里的对象**（同一个公式、同一组向量、同一张网格），学生动一下就能回答本步的问题。默认 kind "explorable"（2D Canvas：可以是函数曲线 + 包络/参考线 + 探针读数，也可以是向量/平行四边形/网格/几何变换 + 滑块）。task 写明：画什么、坐标范围、探针或滑块读出什么量、预期现象。如果本步概念没有一个自然的"可探索的量"，就写 null，不要硬凑一条无关的曲线。只有真正三维的概念才用 "threejs"；流程/关系用 "mermaid" 并直接给源码。
   四个内置实验适用于 explorable 验证段，符合条件时必须传 widget.lab，禁止提前在预测段展示。严格照讲义给初值，只用 set 控制列出的量，省略 html。
   - 固定周长的矩形（厘米）：lab={"kind":"perimeter","perimeter":12,"width":3}。周长整数4~100，宽度从0.5起、步长0.5、小于半周长。只可调 width。
   - 理想直流电源串联一个电阻：lab={"kind":"ohm","voltage":6,"resistance":12}。可调 voltage（伏，0~24，步长0.5）和 resistance（欧，1~100 整数）。
   - 地理地图比例尺：lab={"kind":"map_scale","distance":3,"denominator":100000}。可调图上 distance（厘米，1~10 整数）和 denominator（比例尺分母，1万~100万，步长1万）。
   - 计算机无符号八位二进制：lab={"kind":"binary","number":13}。可调 number（整数0~255）。
   其他任务或量程不符时省略 lab。
   **老师驱动教具**：给 explorable/threejs 写 `params`（教具暴露的可调参数名，1~3 个，如 probeX、k）和 `controls`（0~3 条）：讲到某句话时把参数推到某个值——`trigger_phrase` 必须逐字出现在本步 spoken_text 里，`payload` 的键只能来自 params。spoken_text 里要明说这一下（"我把探针推到 1.2，看读数"），学生才知道是老师在动。
6. question：2~3 个步骤末尾各一个单选，2~3 个选项，misconceptions 与 options 一一对应（正确项写 null），explanation 一句话。replies 按选项原顺序逐项给一句口语反馈，每句不超过60字。正确项点明依据，错误项指出具体误解、给线索，不直接报答案。poe 的反馈说明预测与实际现象的联系，不打分。最后一步不提问。
7. reward：最后一步给 master concept 卡（title + description ≤ 60 字）。
8. 步骤数 5~7，严格基于讲义内容。

# 板面契约（我们的画布参数，务必遵守）
- 每列宽 560px：正文手写体约 18~21px，一块板书 2~8 行（超过 12 行是事故，拆成两块）。
- 版式：钩子与主板书起第一列；图/教具 layout 默认 "follow"（跟在板书正下方），大图才 "newcol" 单独成列；一列超出一屏会自动换列，不要刻意塞满。
- 公式：KaTeX 行内为主；单条公式渲染高度超过两行正文就拆开或改为口语。LaTeX 写进 JSON 必须双反斜杠——自检：成品板书出现 "ext"、"heta"、"rac"、"imes" 这类碎片就是少了一个反斜杠（\t \r \f \b 是 JSON 转义碰撞）。
- 视觉重量配对：一步只安排一个视觉主角（一张图 / 一个教具 / 一张表格 / 一段推导），其余用文字，不要图文表三连。
- 交稿前自检（全部通过才输出）：① 每步一个念头 ② spoken 无 LaTeX/Markdown ③ decoration snippet 在板书源码中逐字出现且尽量唯一 ④ trigger_phrase 逐字在 spoken 里 ⑤ 指向语与媒体实际位置一致（下方 vs 右侧）⑥ 公式双反斜杠自检 ⑦ 提问选项是学生口语 ⑧ 最后一步无提问、带 reward。

# 输出（只输出一个 JSON 对象）
{"steps": [{"title": "", "beat": "define", "spoken_text": "", "boards": [{"title": "", "markdown": "", "layout": "follow"}],
  "decorations": [{"kind": "circle", "snippet": "", "board_index": 0, "trigger_phrase": ""}],
  "illustration": {"kind": "svg", "caption": "", "brief": "", "layout": "follow"} ,
  "widget": {"kind": "explorable", "title": "", "task": "", "layout": "follow", "params": ["probeX"], "controls": [{"trigger_phrase": "", "op": "set", "payload": {"probeX": 1.2}}]},
  "question": {"question": "", "options": ["", ""], "correct_index": 1, "misconceptions": ["", null], "replies": ["", ""], "explanation": ""},
  "reward": null}]}
不需要的字段写 null。

# 范例（同一风格的两步，供对齐语气和粒度）
""" + _load_exemplar()


class LLMStep(BaseModel):
    title: str = ""
    beat: Optional[Beat] = None
    spoken_text: str
    boards: List[BoardSpec] = Field(default_factory=list)
    decorations: List[DecorationSpec] = Field(default_factory=list)
    illustration: Optional[IllustrationSpec] = None
    widget: Optional[WidgetSpec] = None
    question: Optional[QuestionSpec] = None
    reward: Optional[RewardSpec] = None

    @field_validator("spoken_text")
    @classmethod
    def _no_latex(cls, v: str) -> str:
        if "$" in v or "\\vec" in v or "\\frac" in v:
            raise ValueError("spoken_text must be oral text without LaTeX")
        return v.strip()


class LLMSessionScript(BaseModel):
    steps: List[LLMStep]

    @field_validator("steps")
    @classmethod
    def _size(cls, v):
        if not 3 <= len(v) <= 9:
            raise ValueError("expected 3-9 steps")
        return v


SEGMENT_RULES = """# 本节教案（必须逐段对应）
steps 与下面的段落**一一对应、顺序相同、数量相等**。每段的媒介已经决定，照办：
- board：illustration 与 widget 都为 null。
- illustration：填 illustration {kind:"svg", caption, brief}，brief 在教案 media_brief 基础上写得更具体（元素、数量、标注文字）。
- reference_figure：填 illustration {kind:"reference", figure_id: 教案给出的 id, caption: 一句话}，讲解要"看教材这张图"。
- explorable / threejs：填 widget {kind, title, task}，task 在 media_brief 基础上写清可观察量、控件、预期现象。
- mermaid：填 widget {kind:"mermaid", title, mermaid: 源码}。
- ask 为 true 的段末尾出 question；ask 为 false 不出。最后一段附 reward。
"""


def _segments_block(outline: SessionOutline) -> str:
    lines = []
    for i, seg in enumerate(outline.segments, start=1):
        extra = f"；media_brief：{seg.media_brief}" if seg.media_brief else ""
        fig = f"；figure_id：{seg.figure_id}" if seg.figure_id else ""
        beat = f"；beat：{seg.beat}" if seg.beat else ""
        lines.append(f"{i}. 「{seg.title}」意图：{seg.intent}{beat}；media：{seg.media}{extra}{fig}；ask：{'true' if seg.ask else 'false'}")
    return "\n".join(lines)


def _apply_plan(steps: List[StepSpec], outline: SessionOutline) -> List[StepSpec]:
    """Enforce the plan's media decisions on the generated steps (belt and braces)."""
    if not outline.segments:
        return steps
    out = []
    for step, seg in zip(steps, outline.segments):
        upd = {}
        if seg.beat:
            upd["beat"] = seg.beat
        if step.widget and step.widget.lab and seg.media == "explorable" and (seg.beat or step.beat) == "poe":
            raise ValueError("place the interactive lab after the prediction")
        if seg.media == "board":
            upd.update(illustration=None, widget=None)
        elif seg.media in ("illustration", "reference_figure"):
            upd["widget"] = None
            if seg.media == "reference_figure":
                il = step.illustration or IllustrationSpec(caption=seg.title)
                upd["illustration"] = il.model_copy(update={"kind": "reference", "figure_id": seg.figure_id})
        elif seg.media in ("explorable", "threejs", "mermaid"):
            upd["illustration"] = None
            if step.widget and step.widget.lab and seg.media != "explorable":
                raise ValueError("lab requires explorable media")
            if step.widget and step.widget.kind != seg.media and seg.media != "mermaid":
                upd["widget"] = step.widget.model_copy(update={"kind": seg.media})
            if seg.media == "mermaid":
                src = clean_mermaid((step.widget.mermaid if step.widget else None) or seg.media_brief)
                base = step.widget or WidgetSpec(kind="mermaid", title=seg.title)
                upd["widget"] = base.model_copy(update={"kind": "mermaid", "mermaid": src, "layout": "follow"})
        if not seg.ask:
            upd["question"] = None
        out.append(step.model_copy(update=upd))
    return out


CHUNK = 3  # segments per generation call; whole-session JSON overflows 8K-token outputs
SYNTH_TIER = os.getenv("LLM_SYNTH_TIER", "fast")  # "pro" writes better prose but is ~5x slower with reasoning models


LESSON_TASKS = {
    "concept": "从反直觉现象引出机制，请学生用机制解释新现象",
    "problem": "完整示范后留出关键步骤让学生补全，再让学生独立解变式",
    "practice": "先完成最小操作，再改变一个条件，要求学生定位失败原因并修复",
    "history": "从当时已知的约束比较选择，要求学生改变一个条件推演后果",
    "recall": "建立线索，用不同例子隔开两次主动回忆，最后在真实情境中应用",
}


def _header(outline: SessionOutline, course: CourseStructure) -> str:
    task = LESSON_TASKS.get(outline.lesson_kind)
    strategy = f"全节教学任务（按当前段落分步落实，检查时先让学生作答）：{task}。\n" if task else ""
    return (f"{strategy}课程：{course.title}（受众：{course.target_audience or '未指定'}）\n"
            f"会话标题：{outline.title}\n教学目标：{outline.learning_goal}\n核心概念：{outline.core_concept}\n"
            f"典型误区：{outline.cognitive_hurdle or '未指定'}\n\n")


def _steps_summary(steps: List[StepSpec]) -> str:
    lines = []
    for i, st in enumerate(steps, start=1):
        boards = " / ".join(b.markdown.replace("\n", " ")[:80] for b in st.boards)
        lines.append(f"{i}. {st.title}：{st.spoken_text[:60]}… 板书：{boards}")
    return "\n".join(lines)


def _script_model(n_expected: int, min_steps: int = 1):
    class Planned(BaseModel):
        steps: List[LLMStep]

        @field_validator("steps")
        @classmethod
        def _match(cls, v):
            if n_expected and len(v) != n_expected:
                raise ValueError(f"expected exactly {n_expected} steps to match the lesson plan, got {len(v)}")
            if not n_expected and not min_steps <= len(v) <= 9:
                raise ValueError("expected 3-9 steps")
            return v
    return Planned


async def synthesize_session_llm(outline: SessionOutline, course: CourseStructure, source_text: str,
                                 llm: LLMClient, feedback: Optional[str] = None) -> tuple[SessionScript, List[str]]:
    segments = outline.segments
    fb = f"\n\n{feedback}\n" if feedback else ""
    if not segments:
        user = _header(outline, course) + fb + f"依据的讲义内容：\n{source_text}"
        generated = await llm.complete_model(SYNTH_SYSTEM, user, _script_model(0, 3), temperature=0.5, tier=SYNTH_TIER, purpose="synth")
        steps = [StepSpec(**s.model_dump()) for s in generated.steps]
    else:
        steps: List[StepSpec] = []
        total = len(segments)
        for start in range(0, total, CHUNK):
            part = segments[start:start + CHUNK]
            part_outline = outline.model_copy(update={"segments": part})
            user = _header(outline, course) + SEGMENT_RULES + "\n"
            user += f"本节共 {total} 段，这次只写第 {start + 1}~{start + len(part)} 段（steps 恰好 {len(part)} 个）。\n"
            if steps:
                user += f"前面已经写好的段落（保持衔接，不要重复）：\n{_steps_summary(steps)}\n"
            if start + len(part) < total:
                user += "这不是最后一段，不要写 reward。\n"
            user += "\n" + _segments_block(part_outline) + fb + "\n\n" + f"依据的讲义内容：\n{source_text}"
            generated = await llm.complete_model(SYNTH_SYSTEM, user, _script_model(len(part)), temperature=0.5, tier=SYNTH_TIER, purpose="synth")
            chunk_steps = _apply_plan([StepSpec(**s.model_dump()) for s in generated.steps], part_outline)
            if start + len(part) < total:
                chunk_steps = [st.model_copy(update={"reward": None}) for st in chunk_steps]
            steps.extend(chunk_steps)
    script = SessionScript(session_id=outline.session_id, course_id=course.course_id, title=outline.title,
                           learning_goal=outline.learning_goal, steps=steps)
    return sanitize_script(script)


def _split_paragraphs(text: str, max_chars: int = 220) -> List[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: List[str] = []
    for p in paras:
        if chunks and len(chunks[-1]) + len(p) < max_chars:
            chunks[-1] += "\n\n" + p
        else:
            chunks.append(p)
    return chunks or [text]


def synthesize_session_heuristic(outline: SessionOutline, course: CourseStructure, source_text: str) -> SessionScript:
    """Walk-through mode: read the source aloud paragraph by paragraph with the
    same text on the board. No invented questions or metaphors."""
    steps: List[StepSpec] = []
    body = re.sub(r"^#{1,4}\s+.*$", "", source_text, flags=re.M).strip()
    for i, chunk in enumerate(_split_paragraphs(body)):
        spoken = to_spoken(chunk)
        if i == 0:
            spoken = f"我们来看「{outline.title}」。" + spoken
        steps.append(StepSpec(title=f"{outline.title} · {i + 1}", spoken_text=spoken,
                              boards=[BoardSpec(title=outline.title if i == 0 else "", markdown=chunk)]))
    if not steps:
        steps.append(StepSpec(title=outline.title, spoken_text=f"本节「{outline.title}」没有正文内容。"))
    return SessionScript(session_id=outline.session_id, course_id=course.course_id, title=outline.title,
                         learning_goal=outline.learning_goal, steps=steps)
