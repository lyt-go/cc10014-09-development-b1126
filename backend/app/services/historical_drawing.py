"""历史图纸领域服务：与构件登记、档案归档联动，数字化后自动关联构件信息。

扩展：同号图纸按版次管理附件与覆盖区域；图纸员提交发布后才能作为补证附件，
版次停用时关联补证单不能据此正式登记，需图纸员继续完成原补证单。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def find_drawing_version(drawing_no: str, revision: str) -> dict[str, Any] | None:
    """按图纸编号+版次精确定位某一版次的图纸记录（同号图纸可有多个版次行）。"""
    for row in store.rows("historical_drawing"):
        if (
            str(row.get("图纸编号", "")).strip() == drawing_no.strip()
            and str(row.get("版次", "")).strip() == revision.strip()
        ):
            return row
    return None


def split_covered_regions(covered: str) -> list[str]:
    """解析图纸覆盖区域（支持中英文逗号）。"""
    return [p.strip() for p in str(covered or "").replace("，", ",").split(",") if p.strip()]


class HistoricalDrawingService(BaseModuleService):
    MODULE = "historical_drawing"
    ENTITY = "历史图纸"
    OPERATION_TERM = "数字化处理"
    LIST_FIELDS = [
        "图纸编号", "绘制年代", "绘制内容", "比例尺", "保存状况", "数字化状态",
        "归档位置", "版次", "覆盖区域", "附件清单", "备注说明",
    ]
    REQUIRED_FIELDS = ["图纸编号", "绘制年代", "绘制内容"]
    STATUS_ORDER = ["已登记", "待数字化", "已发布", "已归档", "已借出", "已停用"]
    ACTION_RULES = {
        "数字化处理": "待数字化",
        "提交发布": "已发布",
        "执行归档": "已归档",
        "借出图纸": "已借出",
        "停用版次": "已停用",
    }
    NEGATIVE_ACTIONS = ["停用版次"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 通用表单可能以逗号分隔字符串提交附件清单，统一归一化为列表
        attachments = values.get("附件清单")
        if isinstance(attachments, str):
            values = {**values, "附件清单": [
                item.strip() for item in attachments.replace("，", ",").split(",") if item.strip()
            ]}
        return super().create_entry(values)

    def cross_module_verify(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> tuple[bool, str]:
        if action == "数字化处理":
            if entry.get("保存状况", "") in ("严重破损", "无法展开"):
                return False, "图纸保存状况不允许数字化，需先修复"
        if action == "提交发布":
            # 发布前必须交代版次、覆盖区域和附件，附件足以支撑入档才可发布
            if not str(entry.get("版次", "")).strip():
                return False, "图纸缺少版次，不能提交发布"
            if not str(entry.get("覆盖区域", "")).strip():
                return False, "图纸缺少覆盖区域，不能提交发布"
            attachments = entry.get("附件清单") or []
            if not attachments:
                return False, "图纸附件清单为空，附件不足以支撑入档，不能提交发布"
        if action == "执行归档":
            # 如果图纸关联了构件，确认关联构件也已登记
            content = entry.get("绘制内容", "")
            for comp in store.rows("component_registry"):
                if comp.get("构件名称", "") in content and comp.get("status") == "待登记":
                    comp_name = comp.get("构件名称")
                    return False, f"图纸关联构件「{comp_name}」尚未登记确认"
        return True, ""

    def cross_module_effect(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> list[dict]:
        effects = []
        if action == "执行归档":
            # 归档后检查是否有对应档案记录，若有则标记
            drawing_id = entry.get("图纸编号", "")
            for arch in store.rows("archive_mgmt"):
                if arch.get("档案名称", "").find(drawing_id) >= 0:
                    arch["status"] = "已整理"
                    arch["pending"] = False
                    effects.append(dict(arch))
        if action == "停用版次":
            # 版次停用时不关闭关联补证单：图纸员继续在原补证单上换版补图，
            # 这里仅在补证单上标注当前附件版次已停用，便于待办提示。
            drawing_no = str(entry.get("图纸编号", "")).strip()
            stopped_rev = str(entry.get("版次", "")).strip()
            for supp in store.rows("component_supplement"):
                if (
                    str(supp.get("图纸编号", "")).strip() == drawing_no
                    and str(supp.get("附件版次", "")).strip() == stopped_rev
                    and supp.get("status") in ("待图纸审批", "审批退回")
                ):
                    supp["版次停用提示"] = f"附件版次{stopped_rev}已停用，请换版补图"
                    effects.append(dict(supp))
        return effects
