"""抽取 Prompt。

目的：把三个字段组的抽取职责写清楚，避免一次 Prompt 承担全部字段。
功能：提供系统角色与三组任务说明。
使用方式：
    from src.code.shared.prompts import SYSTEM_ROLE, GROUP_PROMPTS

    prompt = GROUP_PROMPTS["salary"]
"""

SYSTEM_ROLE = "你是严谨的招聘信息抽取器，只输出 JSON，不解释，不编造原文没有的信息。"

GROUP_PROMPTS: dict[str, str] = {
    "basic": """只抽取招聘信息中的【基本信息】，输出 JSON 对象。
字段：job_title、company、city、raw_city、employment_type。

规则：
- job_title 和 company 必填，逐字取自原文，不要改写。
- city 必须是以下之一：北京、上海、广州、深圳、杭州、成都、其他；无法判断填“其他”，并保留 raw_city 原文。
- employment_type 取值：full_time、part_time、internship、contract、unknown；无法判断填 unknown。
- 未提及的字段输出 null；不要编造，不要根据公司规模或行业推断。
""",
    "salary": """只抽取招聘信息中的【薪资】，输出 JSON 对象。
字段：salary、evidence。

规则：
- salary 包含 min、max、months、currency，单位统一为千元/月；年薪先换算成月薪。
- 面议、薪资未知或原文未提及时，salary 输出 null，不要编造数字。
- months 未提及输出 null，不要默认 12；currency 仅 CNY。
- evidence.salary 必须是原文中完整的薪资表述，包含数字与单位/K/月数，例如“25-40K·14薪”；只写“薪资”或单个数字无效。
- 不要判断 min 是否小于 max，这一步由下游业务校验完成。
""",
    "requirements": """只抽取招聘信息中的【任职要求】，输出 JSON 对象。
字段：experience_min_years、education、skills、remote_policy、expires_at。

规则：
- education 取值：high_school、associate、bachelor、master、phd、unknown；无法判断填 unknown。
- skills 输出小写、去重、保持原文出现顺序，最多 20 个；只列原文明确提到的技能。
- remote_policy 取值：onsite、hybrid、remote、unknown；“支持远程/混合办公”对应 remote/hybrid。
- expires_at 仅当原文明确写出 YYYY-MM-DD 时填写，否则 null，禁止推算。
- 未提及的字段输出 null 或 unknown，不要编造。
""",
}
