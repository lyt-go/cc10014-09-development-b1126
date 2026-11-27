/**
 * 构件补证（待补证）纯前端领域逻辑。
 *
 * 与后端 app/services/component_supplement.py 的规则保持一致：
 * - 暂存记录保有来源勘查和构件部位，未找到有效图纸的记录不能领用；
 * - 同号图纸适用多个区域时，只能用覆盖该构件部位的附件补证；
 * - 缺图或版次停用时图纸员继续完成原补证单；
 * - 同一来源勘查+构件部位重复提交补证只记一次；
 * - 已办理的构件档案不会被复制。
 */

export type SupplementStatus =
  | '待补证'
  | '待图纸审批'
  | '审批退回'
  | '已补证登记'
  | '已关闭'

export type DrawingLike = {
  图纸编号: string
  版次?: string
  覆盖区域?: string
  附件清单?: string[]
  status?: string
}

export type ComponentLike = {
  id: number
  构件名称: string
  构件部位?: string
  来源勘查?: string
  暂存记录?: boolean
  有效图纸?: string
  status?: string
}

export type SupplementLike = {
  id: number
  补证单号: string
  来源勘查: string
  构件部位: string
  构件名称: string
  图纸编号?: string
  附件版次?: string
  status: SupplementStatus
  重复提交?: number
}

/** 仍在流转中的补证单状态（用于待办快照与停用提示）。 */
export const ACTIVE_SUPPLEMENT_STATUSES: SupplementStatus[] = [
  '待补证',
  '待图纸审批',
  '审批退回',
]

/** 补证去重键：来源勘查 + 构件部位。 */
export function supplementDedupKey(来源勘查: string, 构件部位: string): string {
  return `${来源勘查.trim()}::${构件部位.trim()}`
}

/**
 * 重复提交补证只记一次：同一来源勘查+构件部位无论单据是否办结，
 * 都返回已存在的原单，不新建第二张补证单。
 */
export function findActiveSupplement(
  list: SupplementLike[],
  来源勘查: string,
  构件部位: string,
): SupplementLike | undefined {
  const key = supplementDedupKey(来源勘查, 构件部位)
  return list.find(
    (item) => supplementDedupKey(item.来源勘查, item.构件部位) === key,
  )
}

/** 仅查找仍在流转中的补证单（待办场景使用）。 */
export function findOpenSupplement(
  list: SupplementLike[],
  来源勘查: string,
  构件部位: string,
): SupplementLike | undefined {
  const key = supplementDedupKey(来源勘查, 构件部位)
  return list.find(
    (item) =>
      supplementDedupKey(item.来源勘查, item.构件部位) === key &&
      ACTIVE_SUPPLEMENT_STATUSES.includes(item.status),
  )
}

function splitRegions(raw: string): string[] {
  return raw
    .replace(/，/g, ',')
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)
}

/** 同号图纸适用多个区域时，附件覆盖区域必须包含该构件部位。 */
export function drawingCoversPart(drawing: DrawingLike, 构件部位: string): boolean {
  const regions = splitRegions(String(drawing.覆盖区域 ?? ''))
  return regions.includes(构件部位.trim())
}

/** 图纸能否作为该构件部位的补证附件：已发布、版次未停用、区域覆盖、附件齐全。 */
export function drawingSupplementsPart(
  drawing: DrawingLike | undefined,
  附件版次: string,
  构件部位: string,
): { ok: boolean; reason: string } {
  if (!drawing) {
    return { ok: false, reason: '缺图，请图纸员继续完成原补证单' }
  }
  if (drawing.status === '已停用') {
    return { ok: false, reason: '附件所在版次已停用，请换版后继续完成原补证单' }
  }
  if (drawing.status !== '已发布') {
    return { ok: false, reason: `图纸尚未发布（当前：${drawing.status ?? '未知'}）` }
  }
  if (String(drawing.版次 ?? '').trim() !== 附件版次.trim()) {
    return { ok: false, reason: '附件版次与图纸当前版次不一致' }
  }
  if (!drawingCoversPart(drawing, 构件部位)) {
    return {
      ok: false,
      reason: `附件覆盖区域「${drawing.覆盖区域 ?? ''}」不含构件部位「${构件部位}」，不能用该附件补证`,
    }
  }
  if (!drawing.附件清单 || drawing.附件清单.length === 0) {
    return { ok: false, reason: '图纸附件为空，附件不足以支撑入档' }
  }
  return { ok: true, reason: '' }
}

/** 暂存待补或缺少有效图纸的构件不能领用。 */
export function componentCanBeIssued(
  component: ComponentLike,
  drawing: DrawingLike | undefined,
): { ok: boolean; reason: string } {
  if (component.status === '暂存待补' || component.暂存记录) {
    return { ok: false, reason: '暂存待补记录未找到有效图纸，不能领用' }
  }
  const drawingNo = String(component.有效图纸 ?? '').trim()
  if (!drawingNo) {
    return { ok: false, reason: '构件未关联有效图纸，不能领用' }
  }
  const check = drawingSupplementsPart(
    drawing,
    String(drawing?.版次 ?? ''),
    String(component.构件部位 ?? ''),
  )
  if (!check.ok && drawing) {
    return { ok: false, reason: check.reason }
  }
  if (!drawing) {
    return { ok: false, reason: `关联图纸「${drawingNo}」不存在，不能领用` }
  }
  return { ok: true, reason: '' }
}

/** 已办理的构件档案不会被复制：一张补证单最多对应一份正式档案。 */
export function alreadyRegisteredBySupplement(
  components: ComponentLike[],
  补证单号: string,
): boolean {
  const formal = new Set(['已登记', '已鉴定', '待修复', '已领用'])
  return components.some(
    (item) =>
      (item as ComponentLike & { 补证单号?: string }).补证单号 === 补证单号 &&
      formal.has(String(item.status ?? '')),
  )
}
