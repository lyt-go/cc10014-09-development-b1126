"""测绘构件待补证流程测试。

覆盖场景（前殿、后殿各有一个同编号斗栱）：
1. 图纸未到时登记暂存构件，保有来源勘查和构件部位，无有效图纸不能领用；
2. 测绘员回写测绘结论进入图纸员补证待办；
3. 同号图纸多区域时，只能用覆盖构件部位的附件补证；
4. 图纸审批通过后经补证单转正正式登记，并交代附件足以支撑入档；
5. 缺图/版次停用时退回原补证单，图纸员继续完成原单；
6. 重复提交前殿补证只记一次；
7. 已办理的构件档案不会被复制。
"""
from __future__ import annotations

import pytest

from app.seed import SEED_ROWS
from app.store import store
from app.services.building_survey import BuildingSurveyService
from app.services.component_registry import ComponentRegistryService
from app.services.component_supplement import ComponentSupplementService
from app.services.historical_drawing import HistoricalDrawingService


@pytest.fixture(autouse=True)
def reset_store():
    store._idempotent_log.clear()
    store._resource_locks.clear()
    for name in list(store._tables.keys()):
        if name in SEED_ROWS:
            store._tables[name] = [dict(row) for row in SEED_ROWS[name]]
        else:
            store._tables[name] = []
    yield


survey_service = BuildingSurveyService()
component_service = ComponentRegistryService()
supplement_service = ComponentSupplementService()
drawing_service = HistoricalDrawingService()


# ── 辅助构造 ──
def make_submitted_survey(building: str, part: str, image_no: str):
    survey, missing = survey_service.create_entry({
        "建筑名称": building,
        "勘查部位": part,
        "病害类型": "木构件糟朽",
        "影像编号": image_no,
    })
    assert missing == []
    survey_service.run_action(survey["id"], "开始勘查")
    survey_service.run_action(survey["id"], "提交记录")
    return store.find("building_survey", survey["id"])


def make_drawing(number: str, rev: str, regions: str, attachments: list[str],
                 status: str = "已发布"):
    """创建并按需推进到指定状态的图纸。"""
    drawing, missing = drawing_service.create_entry({
        "图纸编号": number,
        "绘制年代": "清代",
        "绘制内容": "斗栱大样",
        "版次": rev,
        "覆盖区域": regions,
        "附件清单": attachments,
    })
    assert missing == []
    if status == "待数字化":
        drawing_service.run_action(drawing["id"], "数字化处理")
    elif status == "已发布":
        drawing_service.run_action(drawing["id"], "数字化处理")
        drawing_service.run_action(drawing["id"], "提交发布")
    return store.find("historical_drawing", drawing["id"])


def make_hold_component(survey_id: int, building: str, part: str):
    comp, missing = component_service.create_entry({
        "构件名称": "斗栱-DG-01",
        "所属建筑": building,
        "材质类型": "木质",
        "来源勘查": str(survey_id),
        "构件部位": part,
        "暂存记录": "是",
    })
    assert missing == []
    return store.find("component_registry", comp["id"])


def make_supplement(survey_id: int, building: str, part: str, hold_id=None):
    supp, missing = supplement_service.create_entry({
        "补证单号": f"SUP-T-{building}-{part}",
        "来源勘查": str(survey_id),
        "所属建筑": building,
        "构件部位": part,
        "构件名称": "斗栱-DG-01",
        "材质类型": "木质",
        "关联暂存构件": hold_id,
    })
    assert missing == []
    return store.find("component_supplement", supp["id"])


def write_survey_conclusion(supp_id: int):
    row = store.find("component_supplement", supp_id)
    row["测绘结论"] = "斗栱形制测绘完成，单翘单昂，残损集中于斗耳"
    row["测绘员"] = "测绘员甲"
    entry, msg = supplement_service.run_action(supp_id, "回写测绘结论")
    return entry, msg


# ═══════════════════════════════════════════════════════════════════
# 1. 暂存记录保有来源勘查和构件部位，无有效图纸不能领用
# ═══════════════════════════════════════════════════════════════════

def test_hold_component_keeps_source_and_part_and_cannot_issue():
    survey = make_submitted_survey("前殿", "前殿", "IMG-F-1")
    hold = make_hold_component(survey["id"], "前殿", "前殿")

    assert hold["status"] == "暂存待补"
    assert hold["暂存记录"] is True
    assert hold["来源勘查"] == str(survey["id"])
    assert hold["构件部位"] == "前殿"
    assert not hold.get("有效图纸")

    # 暂存记录不能直接确认正式登记
    blocked, msg = component_service.run_action(hold["id"], "确认构件")
    assert blocked is None
    assert "暂存待补" in msg

    # 没有有效图纸不能领用
    blocked, msg = component_service.run_action(hold["id"], "领用构件")
    assert blocked is None
    assert "有效图纸" in msg or "暂存待补" in msg


def test_hold_requires_source_survey_and_part():
    # 声明暂存但不给来源勘查/构件部位时拒绝创建
    entry, missing = component_service.create_entry({
        "构件名称": "斗栱-X",
        "所属建筑": "前殿",
        "材质类型": "木质",
        "暂存记录": "是",
    })
    assert entry is None
    assert set(missing) == {"来源勘查", "构件部位"}


# ═══════════════════════════════════════════════════════════════════
# 2. 测绘结论回写：勘查未完成/结论为空被拒绝，成功后进入图纸员待办
# ═══════════════════════════════════════════════════════════════════

def test_survey_conclusion_writeback_flow():
    survey = make_submitted_survey("前殿", "前殿", "IMG-F-2")
    supp = make_supplement(survey["id"], "前殿", "前殿")

    # 结论为空不能回写
    blocked, msg = supplement_service.run_action(supp["id"], "回写测绘结论")
    assert blocked is None
    assert "测绘结论" in msg

    entry, msg = write_survey_conclusion(supp["id"])
    assert entry is not None, msg
    assert entry["status"] == "待图纸审批"
    assert entry["测绘员"] == "测绘员甲"
    # 图纸员补证待办快照包含该单
    pending = supplement_service.domain_snapshot()["pending_drawing"]
    assert any(item["id"] == supp["id"] for item in pending)


def test_writeback_rejects_unsubmitted_survey():
    survey, _ = survey_service.create_entry({
        "建筑名称": "后殿", "勘查部位": "后殿", "病害类型": "开裂",
    })
    supp, _ = supplement_service.create_entry({
        "补证单号": "SUP-BAD-1", "来源勘查": str(survey["id"]),
        "构件部位": "后殿", "构件名称": "斗栱-DG-01",
    })
    supp_row = store.find("component_supplement", supp["id"])
    supp_row["测绘结论"] = "测绘完成"
    blocked, msg = supplement_service.run_action(supp["id"], "回写测绘结论")
    assert blocked is None
    assert "勘查" in msg


# ═══════════════════════════════════════════════════════════════════
# 3/4/5/6/7. 前殿、后殿同编号斗栱的完整补证场景
# ═══════════════════════════════════════════════════════════════════

def _setup_two_halls():
    front_survey = make_submitted_survey("前殿", "前殿", "IMG-FRONT")
    back_survey = make_submitted_survey("后殿", "后殿", "IMG-BACK")
    front_hold = make_hold_component(front_survey["id"], "前殿", "前殿")
    back_hold = make_hold_component(back_survey["id"], "后殿", "后殿")
    front_supp = make_supplement(front_survey["id"], "前殿", "前殿", front_hold["id"])
    back_supp = make_supplement(back_survey["id"], "后殿", "后殿", back_hold["id"])
    write_survey_conclusion(front_supp["id"])
    write_survey_conclusion(back_supp["id"])
    return front_supp, back_supp, front_hold, back_hold


def test_duplicate_supplement_for_same_source_and_part_counts_once():
    front_survey = make_submitted_survey("前殿", "前殿", "IMG-DUP")
    first = make_supplement(front_survey["id"], "前殿", "前殿")
    before = len(store.rows("component_supplement"))

    # 再次提交同一来源勘查+构件部位：返回原单，不新增
    again, missing = supplement_service.create_entry({
        "补证单号": "SUP-T-前殿-前殿-重复",
        "来源勘查": str(front_survey["id"]),
        "所属建筑": "前殿",
        "构件部位": "前殿",
        "构件名称": "斗栱-DG-01",
    })
    assert missing == []
    assert again["id"] == first["id"]
    assert len(store.rows("component_supplement")) == before
    assert store.find("component_supplement", first["id"])["重复提交"] == 1

    # 第三次提交仍只记一次
    third, _ = supplement_service.create_entry({
        "补证单号": "SUP-T-前殿-前殿-再重复",
        "来源勘查": str(front_survey["id"]),
        "构件部位": "前殿",
        "构件名称": "斗栱-DG-01",
    })
    assert third["id"] == first["id"]
    assert len(store.rows("component_supplement")) == before


def test_duplicate_after_completion_still_counts_once():
    """补证单办结后，同来源勘查+构件部位再次提交仍返回原单，不产生第二张。"""
    front_supp, _, front_hold, _ = _setup_two_halls()
    make_drawing("DG-DRAW-DUP", "V1.0", "前殿",
                 ["DG-DRAW-DUP-V1.0-前殿斗栱详图.pdf"])
    row = store.find("component_supplement", front_supp["id"])
    row.update({"图纸编号": "DG-DRAW-DUP", "附件版次": "V1.0", "图纸员": "图纸员乙"})
    approved, msg = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert approved is not None, msg
    assert approved["status"] == "已补证登记"

    before = len(store.rows("component_supplement"))
    survey_id = row["来源勘查"]
    again, missing = supplement_service.create_entry({
        "补证单号": "SUP-T-前殿-前殿-办结后重复",
        "来源勘查": survey_id,
        "所属建筑": "前殿",
        "构件部位": "前殿",
        "构件名称": "斗栱-DG-01",
    })
    assert missing == []
    assert again["id"] == front_supp["id"]
    assert len(store.rows("component_supplement")) == before
    assert store.find("component_supplement", front_supp["id"])["重复提交"] >= 1
    # 已办理的构件档案依旧只有一份
    archives = [
        c for c in store.rows("component_registry")
        if c.get("补证单号") == row["补证单号"]
    ]
    assert len(archives) == 1


def test_attachment_must_cover_component_part():
    front_supp, back_supp, _, _ = _setup_two_halls()

    # 同号图纸先只覆盖前殿
    drawing = make_drawing(
        "DG-DRAW-01", "V1.0", "前殿",
        ["DG-DRAW-01-V1.0-前殿斗栱详图.pdf"],
    )

    # 前殿补证单关联该附件：区域覆盖，审批通过
    front_row = store.find("component_supplement", front_supp["id"])
    front_row["图纸编号"] = "DG-DRAW-01"
    front_row["附件版次"] = "V1.0"
    front_row["图纸员"] = "图纸员乙"
    approved, msg = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert approved is not None, msg
    assert approved["status"] == "已补证登记"
    assert approved["附件足以入档"] == "是"
    assert approved["入档附件"] == "DG-DRAW-01/V1.0"

    # 后殿补证单误用同号图纸附件：覆盖区域不含后殿，审批被拒，补证事项保留
    back_row = store.find("component_supplement", back_supp["id"])
    back_row["图纸编号"] = "DG-DRAW-01"
    back_row["附件版次"] = "V1.0"
    blocked, msg = supplement_service.run_action(back_supp["id"], "审批通过登记")
    assert blocked is None
    assert "后殿" in msg and "覆盖" in msg
    back_row = store.find("component_supplement", back_supp["id"])
    assert back_row["status"] == "待图纸审批"


def test_front_hall_registers_and_back_hall_keeps_pending_item():
    front_supp, back_supp, front_hold, back_hold = _setup_two_halls()
    make_drawing("DG-DRAW-01", "V1.0", "前殿",
                 ["DG-DRAW-01-V1.0-前殿斗栱详图.pdf"])

    front_row = store.find("component_supplement", front_supp["id"])
    front_row.update({"图纸编号": "DG-DRAW-01", "附件版次": "V1.0", "图纸员": "图纸员乙"})
    supplement_service.run_action(front_supp["id"], "审批通过登记")

    # 前殿暂存构件转正，且图纸信息可支撑领用
    formal = store.find("component_registry", front_hold["id"])
    assert formal["status"] == "已登记"
    assert formal["暂存记录"] is False
    assert formal["有效图纸"] == "DG-DRAW-01"
    assert formal["入档附件"] == "DG-DRAW-01/V1.0"
    assert formal["补证单号"] == front_row["补证单号"]
    issued, msg = component_service.run_action(front_hold["id"], "领用构件")
    assert issued is not None, msg
    assert issued["status"] == "已领用"

    # 后殿补证事项仍然保留，后殿暂存构件仍不能领用
    back_row = store.find("component_supplement", back_supp["id"])
    assert back_row["status"] == "待图纸审批"
    blocked, msg = component_service.run_action(back_hold["id"], "领用构件")
    assert blocked is None
    assert "暂存待补" in msg or "有效图纸" in msg


def test_missing_drawing_returns_original_supplement():
    front_supp, _, _, _ = _setup_two_halls()
    row = store.find("component_supplement", front_supp["id"])
    row.update({"图纸编号": "DG-NOT-EXIST", "附件版次": "V9.9", "图纸员": "图纸员乙"})

    # 缺图：审批通过被拒
    blocked, msg = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert blocked is None
    assert "缺图" in msg or "未登记" in msg

    # 走退回补证：原单保留为审批退回，图纸员继续完成原补证单
    returned, msg = supplement_service.run_action(front_supp["id"], "退回补证")
    assert returned is not None, msg
    assert returned["status"] == "审批退回"
    assert returned["附件足以入档"] == "否"
    # 补证单号不变，仍是同一张单
    assert store.find("component_supplement", front_supp["id"])["id"] == front_supp["id"]


def test_stopped_revision_blocks_registration_and_keeps_original_order():
    front_supp, _, _, _ = _setup_two_halls()
    drawing = make_drawing("DG-DRAW-02", "V1.0", "前殿",
                           ["DG-DRAW-02-V1.0-前殿斗栱详图.pdf"])

    row = store.find("component_supplement", front_supp["id"])
    row.update({"图纸编号": "DG-DRAW-02", "附件版次": "V1.0", "图纸员": "图纸员乙"})

    # 补单打开期间，不同版次图纸先后提交发布：先停用 V1.0
    drawing_service.run_action(drawing["id"], "停用版次")
    assert store.find("historical_drawing", drawing["id"])["status"] == "已停用"

    blocked, msg = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert blocked is None
    assert "停用" in msg
    # 原补证单保留，并带版次停用提示
    supp_row = store.find("component_supplement", front_supp["id"])
    assert supp_row["status"] == "待图纸审批"
    assert "停用" in supp_row.get("版次停用提示", "")

    # 图纸员在原补证单上换用新发布的 V2.0 附件后完成登记
    make_drawing("DG-DRAW-02", "V2.0", "前殿",
                 ["DG-DRAW-02-V2.0-前殿斗栱详图.pdf"])
    row["附件版次"] = "V2.0"
    approved, msg = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert approved is not None, msg
    assert approved["status"] == "已补证登记"
    assert approved["入档附件"] == "DG-DRAW-02/V2.0"


def test_unpublished_drawing_cannot_support_archive():
    front_supp, _, _, _ = _setup_two_halls()
    # 图纸存在但只到待数字化，未发布
    make_drawing("DG-DRAW-03", "V1.0", "前殿",
                 ["DG-DRAW-03-V1.0.pdf"], status="待数字化")
    row = store.find("component_supplement", front_supp["id"])
    row.update({"图纸编号": "DG-DRAW-03", "附件版次": "V1.0"})
    blocked, msg = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert blocked is None
    assert "发布" in msg


def test_approved_supplement_does_not_duplicate_component_archive():
    front_supp, _, front_hold, _ = _setup_two_halls()
    make_drawing("DG-DRAW-04", "V1.0", "前殿",
                 ["DG-DRAW-04-V1.0-前殿斗栱详图.pdf"])
    row = store.find("component_supplement", front_supp["id"])
    row.update({"图纸编号": "DG-DRAW-04", "附件版次": "V1.0", "图纸员": "图纸员乙"})

    before = len(store.rows("component_registry"))
    approved, msg = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert approved is not None, msg
    # 转正暂存构件，没有新增构件档案
    assert len(store.rows("component_registry")) == before
    formal = store.find("component_registry", front_hold["id"])
    assert formal["补证单号"] == row["补证单号"]

    # 重复审批同一补证单：幂等拦截或不再复制档案
    again, _ = supplement_service.run_action(front_supp["id"], "审批通过登记")
    assert again is not None  # 幂等返回原单
    assert len(store.rows("component_registry")) == before
    same_no = [
        c for c in store.rows("component_registry")
        if c.get("补证单号") == row["补证单号"]
    ]
    assert len(same_no) == 1


def test_supplement_without_hold_creates_one_formal_archive_only():
    # 没有暂存构件时，审批通过新建一份正式档案；再次审批不复制
    survey = make_submitted_survey("后殿", "后殿", "IMG-NOHOLD")
    supp = make_supplement(survey["id"], "后殿", "后殿")
    write_survey_conclusion(supp["id"])
    make_drawing("DG-DRAW-05", "V1.0", "后殿",
                 ["DG-DRAW-05-V1.0-后殿斗栱详图.pdf"])
    row = store.find("component_supplement", supp["id"])
    row.update({"图纸编号": "DG-DRAW-05", "附件版次": "V1.0", "图纸员": "图纸员乙"})

    before = len(store.rows("component_registry"))
    approved, msg = supplement_service.run_action(supp["id"], "审批通过登记")
    assert approved is not None, msg
    assert len(store.rows("component_registry")) == before + 1
    formal_id = approved["关联正式构件"]
    formal = store.find("component_registry", formal_id)
    assert formal["status"] == "已登记"
    assert formal["来源勘查"] == str(survey["id"])
    assert formal["构件部位"] == "后殿"

    # 再次审批不产生第二份档案
    supplement_service.run_action(supp["id"], "审批通过登记")
    same_no = [
        c for c in store.rows("component_registry")
        if c.get("补证单号") == row["补证单号"]
    ]
    assert len(same_no) == 1


def test_drawing_publish_requires_revision_region_and_attachments():
    # 缺版次/覆盖区域/附件的图纸不能提交发布
    drawing, _ = drawing_service.create_entry({
        "图纸编号": "DG-EMPTY", "绘制年代": "清代", "绘制内容": "斗栱",
    })
    drawing_service.run_action(drawing["id"], "数字化处理")
    blocked, msg = drawing_service.run_action(drawing["id"], "提交发布")
    assert blocked is None
    assert "版次" in msg or "覆盖区域" in msg or "附件" in msg


def test_back_hall_completes_after_covering_attachment_published():
    # 完整收尾：后殿等覆盖后殿的附件发布后，原补证单继续办理并转正
    front_supp, back_supp, _, back_hold = _setup_two_halls()
    make_drawing("DG-DRAW-06", "V1.0", "前殿",
                 ["DG-DRAW-06-V1.0-前殿斗栱详图.pdf"])

    front_row = store.find("component_supplement", front_supp["id"])
    front_row.update({"图纸编号": "DG-DRAW-06", "附件版次": "V1.0"})
    supplement_service.run_action(front_supp["id"], "审批通过登记")

    # 后殿补证单一直保留
    back_row = store.find("component_supplement", back_supp["id"])
    assert back_row["status"] == "待图纸审批"

    # 后来补了覆盖后殿的同号图纸新附件（V2.0 覆盖前殿,后殿）
    make_drawing("DG-DRAW-06", "V2.0", "前殿,后殿",
                 ["DG-DRAW-06-V2.0-前殿斗栱详图.pdf",
                  "DG-DRAW-06-V2.0-后殿斗栱详图.pdf"])
    back_row.update({"图纸编号": "DG-DRAW-06", "附件版次": "V2.0"})
    approved, msg = supplement_service.run_action(back_supp["id"], "审批通过登记")
    assert approved is not None, msg
    formal = store.find("component_registry", back_hold["id"])
    assert formal["status"] == "已登记"
    assert formal["入档附件"] == "DG-DRAW-06/V2.0"

    # 两张补证单各自独立，前殿档案没有被后殿流程复制
    front_formal = [
        c for c in store.rows("component_registry")
        if c.get("补证单号") == front_row["补证单号"]
    ]
    back_formal = [
        c for c in store.rows("component_registry")
        if c.get("补证单号") == back_row["补证单号"]
    ]
    assert len(front_formal) == 1 and len(back_formal) == 1
    assert front_formal[0]["id"] != back_formal[0]["id"]
