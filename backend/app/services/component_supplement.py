"""构件补证单领域服务：测绘构件图纸未到时的待补证办理流程。

流程：测绘员把测绘结论回写到图纸员补证待办 -> 图纸员关联图纸附件并提交 ->
图纸审批通过后通过关联补证单完成正式登记。

关键规则：
- 暂存记录保有来源勘查和构件部位；未找到有效图纸的构件不能领用。
- 同号图纸适用多个区域时，只能用覆盖该构件部位的附件补证。
- 正式登记需交代采用的附件是否足以支撑入档；缺图或版次停用时让图纸员继续完成原补证单。
- 同一来源勘查+构件部位重复提交补证只记一次（去重）。
- 已办理的构件档案不会被复制（一张补证单最多生成一份正式档案）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.historical_drawing import find_drawing_version, split_covered_regions
from app.store import store


class ComponentSupplementService(BaseModuleService):
    MODULE = "component_supplement"
    ENTITY = "构件补证单"
    OPERATION_TERM = "回写测绘结论"
    LIST_FIELDS = [
        "补证单号", "来源勘查", "所属建筑", "构件部位", "构件名称", "材质类型",
        "测绘结论", "测绘员", "图纸员", "图纸编号", "附件版次", "备注说明",
    ]
    REQUIRED_FIELDS = ["补证单号", "来源勘查", "构件部位", "构件名称"]
    STATUS_ORDER = ["待补证", "待图纸审批", "审批退回", "已补证登记", "已关闭"]
    ACTION_RULES = {
        "回写测绘结论": "待图纸审批",
        "退回测绘": "待补证",
        "审批通过登记": "已补证登记",
        "退回补证": "审批退回",
    }
    NEGATIVE_ACTIONS = ["退回测绘", "退回补证"]

    # 仍在流转中的补证单状态（用于待办快照与停用提示）
    ACTIVE_STATUSES = ("待补证", "待图纸审批", "审批退回")

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记补证单：同一来源勘查+构件部位只允许一张补证单（重复提交只记一次）。

        无论原单处于流转中还是已办结，同键重复提交都返回原单并累加重复次数，
        不产生第二张补证单；缺图/版次停用等情形始终在原单上继续办理。
        """
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        source_survey = str(values.get("来源勘查", "")).strip()
        component_part = str(values.get("构件部位", "")).strip()
        # 去重：相同来源勘查 + 构件部位已存在补证单时，直接返回原单，不再新建
        for row in store.rows(self.MODULE):
            if (
                str(row.get("来源勘查", "")).strip() == source_survey
                and str(row.get("构件部位", "")).strip() == component_part
            ):
                row["重复提交"] = row.get("重复提交", 0) + 1
                return row, []

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        }
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        entry["关联暂存构件"] = values.get("关联暂存构件")
        entry["入档附件"] = ""
        entry["附件足以入档"] = ""
        entry["重复提交"] = 0
        rows.append(entry)
        return entry, []

    # ── 跨模块校验 ──
    def cross_module_verify(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> tuple[bool, str]:
        if action == "回写测绘结论":
            # 来源勘查必须真实存在且已提交/已复核，测绘结论才可回写
            survey_ref = str(entry.get("来源勘查", "")).strip()
            survey = None
            if survey_ref.isdigit():
                survey = store.find("building_survey", int(survey_ref))
            if survey is None:
                # 允许以勘查影像编号等业务键引用
                matched = store.query_by_field("building_survey", "影像编号", survey_ref)
                survey = matched[0] if matched else None
            if survey is None:
                return False, f"来源勘查「{survey_ref}」不存在，不能回写测绘结论"
            if survey.get("status") not in ("已提交", "已复核"):
                return False, (
                    f"来源勘查「{survey_ref}」状态为「{survey.get('status', '')}」，"
                    "需勘查提交后才能回写测绘结论"
                )
            if not str(entry.get("测绘结论") or "").strip():
                return False, "测绘结论为空，不能回写补证待办"

        if action in ("审批通过登记", "退回补证"):
            # 图纸员必须先关联图纸编号与附件版次，单据才能进入审批结论
            drawing_no = str(entry.get("图纸编号", "")).strip()
            attachment_rev = str(entry.get("附件版次", "")).strip()
            if not drawing_no or not attachment_rev:
                if action == "审批通过登记":
                    return False, "尚未关联图纸编号和附件版次，不能审批通过"
                # 退回补证不强制要求图纸信息，但仍记录退回原因
        if action == "审批通过登记":
            ok, reason = self._verify_drawing_supports_archive(entry)
            if not ok:
                return False, reason
        return True, ""

    def _verify_drawing_supports_archive(
        self, entry: dict[str, Any]
    ) -> tuple[bool, str]:
        """校验关联图纸附件是否足以支撑该构件部位正式入档。"""
        drawing_no = str(entry.get("图纸编号", "")).strip()
        attachment_rev = str(entry.get("附件版次", "")).strip()
        component_part = str(entry.get("构件部位", "")).strip()

        # 同号图纸可有多个版次，按编号+版次定位附件所在的具体版本
        drawing = find_drawing_version(drawing_no, attachment_rev)
        if drawing is None:
            # 区分缺图与版次停用/缺失，均要求图纸员继续完成原补证单
            same_no = store.query_by_field("historical_drawing", "图纸编号", drawing_no)
            if not same_no:
                return False, f"图纸「{drawing_no}」未登记，缺图，请图纸员继续完成原补证单"
            stopped = [r for r in same_no if r.get("status") == "已停用"]
            if any(str(r.get("版次", "")) == attachment_rev for r in stopped):
                return False, (
                    f"图纸「{drawing_no}」版次「{attachment_rev}」已停用，"
                    "不能作为入档依据，请图纸员继续完成原补证单"
                )
            return False, (
                f"图纸「{drawing_no}」不存在版次「{attachment_rev}」的附件，"
                "请图纸员继续完成原补证单"
            )

        # 版次停用：附件所在版次已停用时不能作为入档依据
        if drawing.get("status") == "已停用":
            return False, (
                f"图纸「{drawing_no}」版次「{attachment_rev}」已停用，"
                "不能作为入档依据，请图纸员继续完成原补证单"
            )
        if drawing.get("status") != "已发布":
            return False, (
                f"图纸「{drawing_no}」版次「{attachment_rev}」当前状态"
                f"「{drawing.get('status', '')}」，尚未发布，不能作为入档依据"
            )

        # 同号图纸适用多个区域时，只能用覆盖该构件部位的附件补证
        covered_parts = split_covered_regions(str(drawing.get("覆盖区域", "")))
        if component_part not in covered_parts:
            return False, (
                f"图纸「{drawing_no}」附件版次「{attachment_rev}」覆盖区域"
                f"「{drawing.get('覆盖区域', '')}」不含构件部位「{component_part}」，"
                "不能用该附件补证"
            )

        attachments = drawing.get("附件清单") or []
        if not attachments:
            return False, "图纸缺少附件，附件不足以支撑入档，请图纸员继续完成原补证单"
        return True, ""

    # ── 跨模块副作用 ──
    def cross_module_effect(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> list[dict]:
        effects: list[dict] = []
        if action == "审批通过登记":
            registry_rows = store.rows("component_registry")
            # 已办理的构件档案不会被复制：一张补证单只允许生成一份正式档案
            existing = [
                r for r in registry_rows
                if str(r.get("补证单号", "")).strip() == str(entry.get("补证单号", "")).strip()
                and r.get("status") in ("已登记", "已鉴定", "待修复", "已领用")
            ]
            if existing:
                entry["入档附件"] = str(entry.get("附件版次", ""))
                entry["附件足以入档"] = "是"
                effects.append(dict(existing[0]))
                return effects

            # 优先转正关联的暂存构件；没有暂存记录时新建正式档案
            provisional_id = entry.get("关联暂存构件")
            provisional = None
            if isinstance(provisional_id, int):
                provisional = store.find("component_registry", provisional_id)
            elif str(provisional_id or "").strip().isdigit():
                provisional = store.find("component_registry", int(provisional_id))

            attachment_rev = str(entry.get("附件版次", "")).strip()
            drawing_no = str(entry.get("图纸编号", "")).strip()
            archive_note = f"依据图纸{drawing_no}附件版次{attachment_rev}补证入档，附件覆盖构件部位，足以支撑入档"

            if provisional is not None:
                provisional["status"] = "已登记"
                provisional["pending"] = False
                provisional["暂存记录"] = False
                provisional["补证单号"] = entry.get("补证单号")
                provisional["入档附件"] = f"{drawing_no}/{attachment_rev}"
                provisional["附件足以入档"] = "是"
                provisional["有效图纸"] = drawing_no
                provisional["备注说明"] = (
                    f"{provisional.get('备注说明', '')} {archive_note}".strip()
                )
                effects.append(dict(provisional))
                formal = provisional
            else:
                new_id = max((int(r.get("id", 0)) for r in registry_rows), default=0) + 1
                formal = {
                    "id": new_id,
                    "构件名称": entry.get("构件名称", ""),
                    "所属建筑": entry.get("所属建筑", ""),
                    "材质类型": entry.get("材质类型", ""),
                    "年代判定": "",
                    "保存状态": "",
                    "修复历史": "",
                    "登记人": entry.get("图纸员", ""),
                    "备注说明": archive_note,
                    "来源勘查": entry.get("来源勘查", ""),
                    "构件部位": entry.get("构件部位", ""),
                    "补证单号": entry.get("补证单号", ""),
                    "暂存记录": False,
                    "有效图纸": drawing_no,
                    "入档附件": f"{drawing_no}/{attachment_rev}",
                    "附件足以入档": "是",
                    "status": "已登记",
                    "pending": False,
                    "abnormal": False,
                }
                registry_rows.append(formal)
                effects.append(dict(formal))

            entry["入档附件"] = f"{drawing_no}/{attachment_rev}"
            entry["附件足以入档"] = "是"
            entry["关联正式构件"] = formal.get("id")

        elif action == "退回补证":
            # 缺图或版次停用退回：保留原补证单，图纸员继续在原单上补图
            entry["附件足以入档"] = "否"
        elif action == "退回测绘":
            entry["附件足以入档"] = ""
        return effects

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        base["pending_drawing"] = [
            dict(row) for row in store.rows(self.MODULE)
            if row.get("status") in ("待图纸审批", "审批退回")
        ]
        return base
