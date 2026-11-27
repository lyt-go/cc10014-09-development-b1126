"""构件登记领域服务：登记古建筑构件后联动修缮方案中对应修复计划。

扩展：图纸未到时支持「暂存待补」，暂存记录保有来源勘查和构件部位；
返回构件列表时还没找到有效图纸的记录不能领用，待关联补证单审批通过后转正。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.historical_drawing import find_drawing_version, split_covered_regions
from app.store import store


class ComponentRegistryService(BaseModuleService):
    MODULE = "component_registry"
    ENTITY = "构件档案"
    OPERATION_TERM = "确认构件"
    LIST_FIELDS = [
        "构件名称", "所属建筑", "材质类型", "年代判定", "保存状态", "修复历史",
        "登记人", "备注说明", "来源勘查", "构件部位", "补证单号", "有效图纸",
        "入档附件", "暂存记录",
    ]
    REQUIRED_FIELDS = ["构件名称", "所属建筑", "材质类型"]
    STATUS_ORDER = ["待登记", "暂存待补", "已登记", "已鉴定", "待修复", "已领用"]
    ACTION_RULES = {
        "确认构件": "已登记",
        "暂存待补": "暂存待补",
        "提交鉴定": "已鉴定",
        "标记修复": "待修复",
        "领用构件": "已领用",
    }
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记构件：声明暂存待补时保留来源勘查与构件部位，进入暂存而非正式登记。"""
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        want_hold = str(values.get("暂存记录", "")).strip() in ("true", "True", "1", "是", "yes")
        if want_hold and (
            not str(values.get("来源勘查", "")).strip()
            or not str(values.get("构件部位", "")).strip()
        ):
            return None, ["来源勘查", "构件部位"]

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        }
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        if want_hold:
            entry["status"] = "暂存待补"
            entry["pending"] = True
            entry["暂存记录"] = True
            entry["有效图纸"] = ""
            entry["入档附件"] = ""
            entry["附件足以入档"] = ""
        else:
            entry["status"] = "待登记"
            entry["pending"] = True
            entry["暂存记录"] = False
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def cross_module_verify(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> tuple[bool, str]:
        if action == "提交鉴定":
            # 检查构件的所属建筑是否已有勘查记录
            building = entry.get("所属建筑", "")
            surveys = store.query_by_field("building_survey", "建筑名称", building)
            if not surveys:
                return False, f"建筑「{building}」尚无勘查记录，不能提交鉴定"
            if any(s.get("status") not in ("已提交", "已复核") for s in surveys):
                return False, f"建筑「{building}」勘查未完成"
        if action == "标记修复":
            # 标记修复前须有已通过的修缮方案
            plans = store.rows("restoration_plan")
            comp_name = entry.get("构件名称", "")
            matched = [
                p for p in plans
                if p.get("status") == "已通过" and comp_name in str(p.get("工艺要求", ""))
            ]
            if not matched:
                return False, f"构件「{comp_name}」缺少关联的已通过修缮方案"
        if action == "领用构件":
            # 还没找到有效图纸的记录（含暂存待补）不能领用
            if entry.get("status") == "暂存待补" or entry.get("暂存记录"):
                return False, (
                    f"构件「{entry.get('构件名称', '')}」仍是暂存待补记录，"
                    "未找到有效图纸，不能领用"
                )
            drawing_no = str(entry.get("有效图纸", "")).strip()
            if not drawing_no:
                return False, (
                    f"构件「{entry.get('构件名称', '')}」未关联有效图纸，不能领用"
                )
            # 入档附件格式为「图纸编号/版次」，按版次精确定位；无版次信息时任取同号图纸
            archive_attachment = str(entry.get("入档附件", "")).strip()
            revision = archive_attachment.split("/", 1)[1] if "/" in archive_attachment else ""
            drawing = (
                find_drawing_version(drawing_no, revision)
                if revision
                else next(iter(store.query_by_field("historical_drawing", "图纸编号", drawing_no)), None)
            )
            if drawing is None:
                same_no = store.query_by_field("historical_drawing", "图纸编号", drawing_no)
                if not same_no:
                    return False, f"关联图纸「{drawing_no}」不存在，不能领用"
                drawing = same_no[0]
            if drawing.get("status") in ("已停用",):
                return False, (
                    f"关联图纸「{drawing_no}」版次「{drawing.get('版次', '')}」已停用，不能领用"
                )
            if drawing.get("status") != "已发布":
                return False, (
                    f"关联图纸「{drawing_no}」尚未发布（当前：{drawing.get('status', '')}），"
                    "不能领用"
                )
            # 同号图纸多区域时，附件须覆盖构件部位
            part = str(entry.get("构件部位", "")).strip()
            covered_parts = split_covered_regions(str(drawing.get("覆盖区域", "")))
            if part and covered_parts and part not in covered_parts:
                return False, (
                    f"关联图纸「{drawing_no}」覆盖区域不含构件部位「{part}」，不能领用"
                )
        if action == "确认构件":
            # 暂存记录不能直接确认，必须走补证单转正
            if entry.get("status") == "暂存待补" or entry.get("暂存记录"):
                return False, (
                    f"构件「{entry.get('构件名称', '')}」是暂存待补记录，"
                    "需通过关联补证单审批后完成正式登记"
                )
        return True, ""

    def cross_module_effect(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> list[dict]:
        effects = []
        if action == "标记修复":
            # 标记后联动更新修缮方案中对应工序
            comp_name = entry.get("构件名称", "")
            for plan in store.rows("restoration_plan"):
                if comp_name in str(plan.get("工艺要求", "")):
                    plan["构件修复已登记"] = True
                    effects.append(dict(plan))
        return effects
