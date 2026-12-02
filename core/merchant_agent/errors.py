"""领域异常：供审批链路（生效/驳回）与 API 层区分失败语义。"""


class ChangeNotFound(LookupError):
    """变更 id 不存在，或变更所指向的 SKU 不存在。"""


class AlreadyDecided(RuntimeError):
    """变更已被审批（approved/rejected/applied），不能再处理。"""
