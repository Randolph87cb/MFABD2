"""Pure data contract for the high-level daily automation plan.

This module intentionally imports no game automation modules.  Runner references
are descriptive strings so inspecting or serializing a plan cannot launch the
game, click the UI, access the network, or write external state.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Tuple


FAST_PRESET = "fast"
DETAILED_PRESET = "detailed"
DAILY_PRESETS = (FAST_PRESET, DETAILED_PRESET)
REWARD_RECHECK_PHASE_IDS = frozenset({"task_rewards", "activity_rewards", "pass_rewards", "mail_rewards"})
RECHECK_PHASE_IDS = REWARD_RECHECK_PHASE_IDS | {"arena"}

IMPLEMENTED = "implemented"
PARTIAL = "partial"
MISSING = "missing"


@dataclass(frozen=True)
class DailyStage:
    """One immutable stage in a plan for a selected preset."""

    id: str
    name: str
    availability: str
    implemented: bool
    unavailable_reason: str | None
    safety_gate: str
    current_runners: Tuple[str, ...]
    fast_enabled: bool
    detailed_enabled: bool
    enabled: bool

    @property
    def runnable(self) -> bool:
        """Whether the selected preset may execute this fully implemented stage."""

        return self.enabled and self.implemented

    @property
    def current_runnable(self) -> bool:
        """Whether the compatibility runner has a real local capability for this stage."""

        return self.enabled and bool(self.current_runners)

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-compatible stage data for a CLI or other presentation layer."""

        return {
            "id": self.id,
            "name": self.name,
            "availability": self.availability,
            "implemented": self.implemented,
            "unavailable_reason": self.unavailable_reason,
            "safety_gate": self.safety_gate,
            "current_runners": list(self.current_runners),
            "enabled_by_preset": {
                FAST_PRESET: self.fast_enabled,
                DETAILED_PRESET: self.detailed_enabled,
            },
            "enabled": self.enabled,
            "runnable": self.runnable,
            "current_runnable": self.current_runnable,
        }


@dataclass(frozen=True)
class _StageDefinition:
    id: str
    name: str
    availability: str
    unavailable_reason: str | None
    safety_gate: str
    current_runners: Tuple[str, ...] = ()
    fast_enabled: bool = True
    detailed_enabled: bool = True

    @property
    def implemented(self) -> bool:
        return self.availability == IMPLEMENTED

    def for_preset(self, preset: str) -> DailyStage:
        enabled = self.fast_enabled if preset == FAST_PRESET else self.detailed_enabled
        return DailyStage(
            id=self.id,
            name=self.name,
            availability=self.availability,
            implemented=self.implemented,
            unavailable_reason=self.unavailable_reason,
            safety_gate=self.safety_gate,
            current_runners=self.current_runners,
            fast_enabled=self.fast_enabled,
            detailed_enabled=self.detailed_enabled,
            enabled=enabled,
        )


_STAGES = (
    _StageDefinition(
        id="start",
        name="启动游戏",
        availability=IMPLEMENTED,
        unavailable_reason=None,
        safety_gate="必须通过单实例、每日一次状态领取和网络检查，并在继续前确认已返回主页。",
        current_runners=(
            "daily_automation.enter_game_logged",
            "daily_automation.ensure_home",
        ),
    ),
    _StageDefinition(
        id="quick_hunt",
        name="快速狩猎扫荡",
        availability=PARTIAL,
        unavailable_reason="新版每日结算执行已解锁狩猎场及圣石洞穴的免费MAX，金币/史莱姆保持0次；独立意图、精确免费资源扣减及耗尽验证。尚未覆盖冒险航线扫荡、米饭分配与剩余米饭续打。",
        safety_gate="仅使用已解锁目标和每日免费次数；无红点时必须可安全跳过。",
        current_runners=(
            "settlement_hunt.run_settlement_hunts",
        ),
    ),
    _StageDefinition(
        id="equipment_daily",
        name="装备制作与炼制日常",
        availability=MISSING,
        unavailable_reason="当前代码没有装备制作、强化、分解和精炼流程。",
        safety_gate="实现前必须限定低价装备和精炼白名单，禁止处理锁定或高价值装备。",
    ),
    _StageDefinition(
        id="free_gacha",
        name="免费抽卡",
        availability=IMPLEMENTED,
        unavailable_reason=None,
        safety_gate="优先已验证零费用合并领取，战斗全部完成且价格栏明确为空；费用不明只在未输入前保留原免费入口，任何批次未决禁止回退。",
        current_runners=("daily_automation._run_free_gacha_phase", "settlement_batch.run_settlement_batch"),
    ),
    _StageDefinition(
        id="chapter_collection",
        name="单章地图采集",
        availability=PARTIAL,
        unavailable_reason="现有流程覆盖第1章普通安全卢戈镇吸收、探查复核、卢戈森林宝箱预览，以及吸收冷却时的卢戈森林深处地图只读预览与已激活魔法阵免费往返卢戈森林；尚未覆盖其余地图、探查施放与拾取或整章采集。",
        safety_gate="只能进入已解锁且传送点可用的地图，达到日常采集目标后立即停止。",
        current_runners=("chapter_collection.run_chapter_absorb", "chapter_probe.run_chapter_probe_recheck",
                         "chapter_probe.run_lugo_forest_preview", "chapter_probe.run_lugo_forest_depths_preview",
                         "chapter_probe.run_lugo_forest_portal_recheck",
                         "chapter_probe.run_lugo_forest_transfer"),
    ),
    _StageDefinition(
        id="arena",
        name="竞技场",
        availability=IMPLEMENTED,
        unavailable_reason=None,
        safety_gate="每轮重读竞技场免费次数，仅用免费酒，确认余量为零并返回主页。禁止购买或补充。",
        current_runners=("settlement_arena.run_settlement_arena",),
    ),
    _StageDefinition(
        id="season_activity",
        name="赛季活动快速战斗",
        availability=PARTIAL,
        unavailable_reason="现有流程覆盖已三星普通5的免费AP快速战斗，未解锁/免费AP耗尽安全返回；魔兽时期及准备期三队锁定仍只读，普通未通关解锁和魔兽正式战斗不启用。",
        safety_gate="仅能执行已解锁的免费战斗，禁止购买体力、刷新次数或自动消耗付费货币。",
        current_runners=("season_quick.run_season_quick", "season_activity.run_mamono_preparation_recheck"),
    ),
    _StageDefinition(
        id="weekly",
        name="周常任务",
        availability=PARTIAL,
        unavailable_reason="现有流程覆盖按游戏周分别去重、不同小屋的四次免费点赞、街机页面访问及末日之书一次战斗；尚未覆盖周常钓鱼。",
        safety_gate="必须按游戏周期幂等记录，同一周期不得重复消耗资源。",
        current_runners=(
            "weekly_cabin.run_weekly_cabin",
            "weekly_cabin.run_weekly_cabin_second_like",
            "weekly_cabin.run_weekly_cabin_third_like",
            "weekly_cabin.run_weekly_cabin_fourth_like",
            "weekly_arcade.run_weekly_arcade",
            "weekly_lastnight.run_weekly_lastnight",
        ),
    ),
    _StageDefinition(
        id="daily_claims",
        name="日常任务领取",
        availability=PARTIAL,
        unavailable_reason=(
            "现有流程优先零费用批次覆盖营业额、常客、渔笼及玩法已得奖励，组件共享回执去重；单项保留独立意图，并覆盖装饰币余额及每日额度只读复核、广场每日祈求和露比雅（沙漠之刺）一次免费谈心，"
            "尚未覆盖其余服装谈心、装饰币拾取及餐馆升级等日常；公会相关内容按用户要求排除，不作为缺口。"
        ),
        safety_gate="只有所有日常领取子项均可验证完成或安全跳过后，才能标记为已实现。",
        current_runners=(
            "daily_settlement.run_settlement_business",
            "restaurant_decor.run_restaurant_decor_recheck",
            "plaza_prayer.run_plaza_prayer",
            "daily_intimacy.run_daily_intimacy",
        ),
    ),
    _StageDefinition(
        id="task_rewards",
        name="任务页奖励（每日/每周）",
        availability=IMPLEMENTED,
        unavailable_reason=None,
        safety_gate="仅点击可领取的每日与每周奖励，无可领奖励时安全返回主页。",
        current_runners=("task_rewards.run_task_rewards",),
    ),
    _StageDefinition(
        id="activity_rewards",
        name="活动页奖励",
        availability=IMPLEMENTED,
        unavailable_reason=None,
        safety_gate="只处理可验证的领奖入口和结算弹窗，无红点时允许跳过。",
        current_runners=("activity_rewards.run_activity_rewards",),
    ),
    _StageDefinition(
        id="pass_rewards",
        name="通行证奖励",
        availability=IMPLEMENTED,
        unavailable_reason=None,
        safety_gate="只领取已解锁的免费或已拥有通行证奖励，不得购买通行证。",
        current_runners=("pass_rewards.run_pass_rewards",),
    ),
    _StageDefinition(
        id="mail_rewards",
        name="邮件奖励",
        availability=IMPLEMENTED,
        unavailable_reason=None,
        safety_gate="仅执行普通邮件和商品邮件的全部领取，无红点时允许跳过。",
        current_runners=("mail_rewards.run_mail_rewards",),
    ),
    _StageDefinition(
        id="roguelike",
        name="肉鸽塔每日快速战斗",
        availability=MISSING,
        unavailable_reason="当前代码没有肉鸽塔识别与战斗流程。",
        safety_gate="仅使用每日免费 AP，不得为补充次数消耗付费货币。",
        fast_enabled=False,
    ),
    _StageDefinition(
        id="arbitrage",
        name="商店套利",
        availability=MISSING,
        unavailable_reason="当前代码没有商店价格识别、进货、售出或料理制作流程。",
        safety_gate="涉及买卖的高风险阶段必须显式开启，并设置商品白名单、价格阈值与最大花费。",
    ),
    _StageDefinition(
        id="full_map_collection",
        name="完整地图采集",
        availability=MISSING,
        unavailable_reason="当前代码没有跨卡带的完整地图采集流程。",
        safety_gate="必须限定为已解锁传送点的地图，并保存每周幂等进度以防重复扫图。",
    ),
    _StageDefinition(
        id="close_game",
        name="结束游戏",
        availability=MISSING,
        unavailable_reason="当前每日主流程完成后不会关闭游戏。",
        safety_gate="只能关闭已确认的 BrownDust II 窗口或进程，禁止按模糊名称终止其他进程。",
    ),
)


DAILY_STAGE_IDS = tuple(stage.id for stage in _STAGES)


def _validate_preset(preset: str) -> None:
    if preset not in DAILY_PRESETS:
        choices = ", ".join(DAILY_PRESETS)
        raise ValueError(f"unknown daily preset {preset!r}; expected one of: {choices}")


def get_daily_plan(preset: str) -> Tuple[DailyStage, ...]:
    """Return all 17 stages in fixed order for ``preset``."""

    _validate_preset(preset)
    return tuple(stage.for_preset(preset) for stage in _STAGES)


def get_runnable_stages(preset: str) -> Tuple[DailyStage, ...]:
    """Return enabled stages that have a complete local implementation."""

    return tuple(stage for stage in get_daily_plan(preset) if stage.runnable)


def get_current_stages(preset: str) -> Tuple[DailyStage, ...]:
    """Return enabled stages backed by any existing local runner, including partial ones."""

    return tuple(stage for stage in get_daily_plan(preset) if stage.current_runnable)


def daily_plan_to_dict(preset: str, *, runnable_only: bool = False) -> dict[str, Any]:
    """Serialize a selected plan into a stable JSON-compatible dictionary."""

    full_plan = get_daily_plan(preset)
    returned_plan = (
        tuple(stage for stage in full_plan if stage.runnable)
        if runnable_only
        else full_plan
    )
    return {
        "preset": preset,
        "runnable_only": runnable_only,
        "contract_stage_count": len(full_plan),
        "enabled_stage_count": sum(stage.enabled for stage in full_plan),
        "runnable_stage_count": sum(stage.runnable for stage in full_plan),
        "current_runnable_stage_count": sum(stage.current_runnable for stage in full_plan),
        "returned_stage_count": len(returned_plan),
        "stages": [stage.to_dict() for stage in returned_plan],
    }
