"""业务契约模型。

目的：给两个编排项目提供同一份字段、类型、枚举和结构校验。
功能：
- JobPosting：最终可交付对象，供结构验收使用
- BasicFields / SalaryFields / RequirementsFields：三个抽取组的局部契约
使用方式：
    from src.code.shared.contract import JobPosting, BasicFields

    posting = JobPosting.model_validate(payload)
    basic = BasicFields.model_validate(partial)
"""

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EmploymentType(str, Enum):
    full_time = "full_time"
    part_time = "part_time"
    internship = "internship"
    contract = "contract"
    unknown = "unknown"


class RemotePolicy(str, Enum):
    onsite = "onsite"
    hybrid = "hybrid"
    remote = "remote"
    unknown = "unknown"


class Education(str, Enum):
    high_school = "high_school"
    associate = "associate"
    bachelor = "bachelor"
    master = "master"
    phd = "phd"
    unknown = "unknown"


class City(str, Enum):
    beijing = "北京"
    shanghai = "上海"
    guangzhou = "广州"
    shenzhen = "深圳"
    hangzhou = "杭州"
    chengdu = "成都"
    other = "其他"


class Currency(str, Enum):
    CNY = "CNY"


class Salary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: float | None = Field(ge=0, le=1000, description="月薪下限，单位千元")
    max: float | None = Field(ge=0, le=1000, description="月薪上限，单位千元")
    months: int | None = Field(ge=12, le=24, description="年薪月数，12-24；未提及为 null")
    currency: Currency | None = Field(description="币种，v1 仅 CNY")


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    salary: str | None = Field(max_length=200, description="原文中的薪资片段，逐字复制")


class JobPosting(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    job_title: str = Field(min_length=1, max_length=60, description="岗位名称，1-60 字符")
    company: str = Field(min_length=1, max_length=80, description="公司名称，1-80 字符")
    city: City = Field(description="城市枚举；无法判断填其他")
    raw_city: str | None = Field(max_length=80, description="原文中的城市表述，不做归一")
    salary: Salary | None = Field(description="薪资对象，单位千元/月；未提及为 null")
    employment_type: EmploymentType = Field(description="用工类型；无法判断填 unknown")
    remote_policy: RemotePolicy = Field(description="办公方式；无法判断填 unknown")
    experience_min_years: float | None = Field(ge=0, le=50, description="最低经验年限；未提及为 null")
    education: Education = Field(description="学历要求；无法判断填 unknown")
    skills: list[str] = Field(max_length=20, description="技能列表，小写、去重、保序")
    expires_at: str | None = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="截止日期 YYYY-MM-DD；未写出为 null，禁止推算",
    )
    evidence: Evidence = Field(description="证据对象；salary 非 null 时其 salary 必须是原文片段")

    @field_validator("skills")
    @classmethod
    def normalize_skills(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in value:
            skill = item.strip().lower()
            if not skill:
                continue
            if len(skill) > 30:
                raise ValueError(f"R5: skill 超过 30 字符: {skill!r}")
            if skill not in seen:
                seen.add(skill)
                result.append(skill)
        return result


class BasicFields(BaseModel):
    """基本信息组：实体与城市归一。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    job_title: str = Field(min_length=1, max_length=60, description="岗位名称")
    company: str = Field(min_length=1, max_length=80, description="公司名称")
    city: City = Field(description="城市枚举；无法判断填其他")
    raw_city: str | None = Field(max_length=80, description="原文城市表述")
    employment_type: EmploymentType = Field(description="用工类型；无法判断填 unknown")


class SalaryFields(BaseModel):
    """薪资组：数值、月数与原文证据。"""

    model_config = ConfigDict(extra="forbid")

    salary: Salary | None = Field(description="薪资对象；面议或未提及为 null")
    evidence: Evidence = Field(description="证据对象，salary 非 null 时必填")

    @model_validator(mode="after")
    def check_evidence(self):
        """证据必须包含薪资区间与月数的关键数字，避免只回一个“薪资”。"""
        if self.salary is not None:
            text = (self.evidence.salary or "").strip()
            for value in (self.salary.min, self.salary.max, self.salary.months):
                if value is not None and f"{value:g}" not in text:
                    raise ValueError(f"R6: evidence.salary 必须包含 {value:g}，实际 {text!r}")
        return self


class RequirementsFields(BaseModel):
    """要求组：经验、学历、技能、办公方式与截止日期。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    experience_min_years: float | None = Field(ge=0, le=50, description="最低经验年限")
    education: Education = Field(description="学历要求；无法判断填 unknown")
    skills: list[str] = Field(max_length=20, description="技能列表，小写、去重、保序")
    remote_policy: RemotePolicy = Field(description="办公方式；无法判断填 unknown")
    expires_at: str | None = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="截止日期；未写出为 null，禁止推算",
    )

    @field_validator("skills")
    @classmethod
    def normalize_skills(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in value:
            skill = item.strip().lower()
            if not skill:
                continue
            if len(skill) > 30:
                raise ValueError(f"R5: skill 超过 30 字符: {skill!r}")
            if skill not in seen:
                seen.add(skill)
                result.append(skill)
        return result
