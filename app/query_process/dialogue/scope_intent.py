"""P31：区分辨认手边设备、否定购买意向和真正的型号排除。"""
import re
import unicodedata

from app.query_process.query_planning import _model_identifiers
from app.query_process.tuning import current_query_tuning

# 只截取辨认实物或选择对应手册的请求，不匹配“哪台更轻 / 哪款更合适”。
_WHICH = r"哪(?:一)?(?:台|款|个型号|种型号|份手册|本说明书)"
_END = r"(?=了?[呢啊吗呀]?(?:[，。？！、,.?!；;：:\s]|$))"
_IDENTIFY = re.compile(
    rf"(?:没(?:有)?(?:弄清楚?|分清楚?|看清楚?|搞清楚?)|不(?:确定|知道|清楚)|分不清|认不出)"
    rf"[^，。？！,.?!；;]{{0,18}}?(?:是|对应|该查|该看|该用){_WHICH}{_END}"
    rf"|(?:手边|手上|手里|在用的|我的|这台|这款)(?:的|这台|机器|设备|到底|究竟|具体|现在){{0,4}}是{_WHICH}{_END}"
    rf"|(?:该|应该)(?:查|看|用){_WHICH}{_END}"
    r"|(?:不确定|分不清|没看清|没弄清|不知道)(?:自己|手边|手上|手里|在用的|我的|这台|机器|的|具体){0,6}型号"
    r"(?=[，。？！,.?!；;\s]|$)"
)
# 否定购买必须单独成句，紧随具体品牌、型号或修饰语时仍交给原排除规则。
_NO_PURCHASE = re.compile(
    r"^(?:我们|我)?(?:并非|并不是|不是|不打算|不想|不需要)(?:想要|想|要|打算)?"
    r"(?:购买|采购|买|选购|换购)(?:一台|一款)?(?:新机器|新设备|新机|新品|新电脑|新打印机)?"
    r"(?:的)?[，。；,;！!]\s*"
)


def needs_identification(query):
    """明确表示无法区分设备时，不允许历史主体或“分别”触发商品查询。"""
    if not getattr(current_query_tuning(), "refine_scope", False):
        return False
    text = unicodedata.normalize("NFKC", query)
    return bool(_IDENTIFY.search(text) and (
        len(_model_identifiers(text)) >= 2 or re.search(r"铭牌|型号|标签|机型|手册|说明书", text)))


def comparison_prefix(prefix):
    """只在两个显式命中之前使用，不处理型号之间或之后的否定。"""
    if getattr(current_query_tuning(), "refine_scope", False):
        return _NO_PURCHASE.sub("", prefix, count=1)
    return prefix
