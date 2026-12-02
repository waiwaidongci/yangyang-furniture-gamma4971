"""Input contract for 二手布面家具清洁耗量配给."""
from pydantic import BaseModel, ConfigDict, Field, model_validator


SLUG = 'yangyang-furniture-gamma'
TITLE = '二手布面家具清洁耗量配给'
METHOD = 'Gamma 广义线性回归'
TEAM = '南樟社区循环中心三人家具翻新工位'
WORKFLOW = '每张布面椅或软垫登记面积、吸水性、前次测试残痕及污染评分。固定一杯用量常造成小垫剩液、大椅中途取液，工作台没有分次领用记录。'
DOWNSTREAM = '向配料岗交接每件预估水基清洁液用量和补给优先级，按量杯刻度与当班可领毫升数分配。'
RESOURCE = 'upholstery-cleaning-logs'
SAMPLE_FILE = 'nanzhang-upholstery-fluid-F11.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    fabric: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    area_m2: float = Field(ge=0.05, le=25)
    absorbency_pct: float = Field(ge=0, le=100)
    soil_grade: int = Field(ge=1, le=5)
    retest_needed: int = Field(ge=0, le=1)
    queue_hours: float = Field(ge=0, le=72)
    used_ml: float = Field(ge=0, le=8000)
    observed: int = Field(ge=0, le=1)
    censored: int = Field(0, ge=0, le=1)

    @model_validator(mode="after")
    def lower_bound_is_measured(self):
        if self.censored and not self.observed:
            raise ValueError("censored marks a measured lower bound and requires observed=1.")
        if self.censored and self.used_ml <= 0:
            raise ValueError("A censored trial row needs the positive volume it actually consumed.")
        return self


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    # The original single-multiplier tuning knob is kept for older clients.
    reserve_quantile: float | None = Field(None, ge=0.55, le=0.9)
    # Smallest-to-largest candidate multipliers tried per fabric.
    portion_multipliers: list[float] = Field(
        default_factory=lambda: [round(1.0 + 0.05 * index, 2) for index in range(21)],
        min_length=1, max_length=40,
    )
    # Share of holdout chairs that must be known enough before a tier qualifies.
    coverage_target: float = Field(0.9, ge=0.5, le=1.0)
    # Measured records that arrived after the original calibration.  They are
    # forced into the next holdout so the old tier is re-judged on unseen data.
    late_record_ids: list[str] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def ascending_candidates(self):
        if any(value <= 0 for value in self.portion_multipliers):
            raise ValueError("portion_multipliers must all be strictly positive.")
        if any(later <= earlier for earlier, later in zip(self.portion_multipliers, self.portion_multipliers[1:])):
            raise ValueError("portion_multipliers must be strictly ascending.")
        return self


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
