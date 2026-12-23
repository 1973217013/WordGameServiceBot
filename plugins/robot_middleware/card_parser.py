from dataclasses import dataclass

from plugins.robot_middleware.template_parser import (
    HEADING_PATTERN,
    TemplateParseError,
    normalize_field_label,
    normalize_title_label,
)


@dataclass
class FilledField:
    """玩家填写的单个字段：标题路径 + 字段名（带中文冒号）+ 字符串值。"""

    title_path: list[str]
    field_key: str
    value: str


def parse_filled_card(
    text: str,
    known_labels: "set[str] | frozenset[str] | None" = None,
) -> list[FilledField]:
    """解析玩家填写的角色卡正文（不含首行卡名）。

    - 标题行 # 维护层级路径，规则与模板解析一致：禁止跳级、顶层为单个 #
    - 字段行以中文 ：或英文 : 分隔，按首个冒号拆分；左侧字段名规范化为
      带中文冒号，右侧值仅去首尾空白，原样保留为字符串。

    多行值：传入 ``known_labels``（模板已定义字段名的规范化集合）后，只有
    命中白名单的 ``字段：`` 行才开启新字段；其余非标题行（值内手动换行的文本，
    甚至包含冒号的句子）都作为上一字段值的延续，用换行拼接。
    ``known_labels=None`` 为严格模式：任何非标题行都必须是合法字段行，否则报错，
    供离线脚本 / 无模板上下文使用。空行始终忽略（不保留为段落空行）。
    """
    stack: list[tuple[int, str]] = []
    result: list[FilledField] = []
    current: FilledField | None = None

    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue

        match = HEADING_PATTERN.match(line)
        if match:
            level = len(match.group(1))
            title = normalize_title_label(match.group(2))
            if not title:
                raise TemplateParseError(f"第 {line_no} 行标题为空")

            while stack and stack[-1][0] >= level:
                stack.pop()

            parent_level = stack[-1][0] if stack else 0
            if level != parent_level + 1:
                if parent_level == 0:
                    raise TemplateParseError(
                        f"第 {line_no} 行标题“{title}”层级错误："
                        "顶层标题必须以单个 # 开头"
                    )
                raise TemplateParseError(
                    f"第 {line_no} 行标题“{title}”层级跳跃："
                    f"缺少第 {parent_level + 1} 级标题"
                )
            stack.append((level, title))
            # 进入新标题后，旧标题下的字段不能再作为续行目标
            current = None
            continue

        if not stack:
            raise TemplateParseError(f"第 {line_no} 行字段没有所属标题")

        positions = [p for p in (line.find("："), line.find(":")) if p >= 0]
        pos = min(positions) if positions else -1
        name_part = line[:pos].strip() if pos >= 0 else ""
        candidate = normalize_field_label(name_part) if name_part else ""

        is_field_start = pos >= 0 and bool(name_part) and (
            known_labels is None or candidate in known_labels
        )

        if is_field_start:
            title_path = [title for _, title in stack]
            field = FilledField(title_path, candidate, line[pos + 1:].strip())
            result.append(field)
            current = field
            continue

        if known_labels is None:
            # 严格模式：保留历史报错口径
            if not positions:
                raise TemplateParseError(
                    f"第 {line_no} 行“{line}”缺少冒号，填写格式应为 字段名：值"
                )
            raise TemplateParseError(f"第 {line_no} 行字段名不能为空")

        # 白名单模式：视为上一字段值的手动换行续写
        if current is None:
            raise TemplateParseError(
                f"第 {line_no} 行“{line}”不是模板中已定义的字段，"
                "且前面没有可续写的字段；请先写“字段名：”再填写内容"
            )
        if current.value:
            current.value += "\n" + line
        else:
            current.value = line

    return result


def split_create_prefix(first_line: str) -> tuple[str | None, str]:
    """拆分 ``/新建角色卡`` 首行的可选“目标用户”前缀。

    角色卡正文是多行 ``字段：值``，目标前缀只可能出现在首行：

    - ``张三>>哥布林`` -> ``("张三", "哥布林")``：纯文本指定目标（管理员）；
    - ``>>哥布林``     -> ``(None, "哥布林")``：@ 段被消息段提取后残留的前导分隔；
    - ``哥布林``       -> ``(None, "哥布林")``：未指定文本目标（自己或 @ 目标）。

    返回 ``(user_text, card_name)``；``user_text`` 非空表示需再经群成员解析，
    为 ``None`` 时目标由 @ 段或“创建者本人”决定。
    """
    line = (first_line or "").strip()
    if ">>" not in line:
        return None, line

    left, _, right = line.partition(">>")
    left = left.strip()
    right = right.strip()
    if left:
        return left, right
    return None, right
