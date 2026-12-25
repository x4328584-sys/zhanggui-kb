"""P32 对设备固件设置问句的本地复核。只允许目录全名和封闭的操作词汇。"""
import asyncio
import re
import sqlite3
import unicodedata

from workflow_logging import logger

SENSITIVE = re.compile(r"密\s*码|口令|密钥|验证码")
_FIRMWARE = re.compile(r"BIOS|UEFI", re.I)
_QUESTION = re.compile(r"怎么|如何|哪个|哪些|能否|是否|可不可以|吗|[?？]")
_ACTION = re.compile(r"开机|检查|验证|启用|设置|选项|保存|配置|权限|修改|菜单")
# 不收值、不允许任意参数、附带说明或自由文本。按最长词逐个消费，避免嵌套重复正则。
_WORD = re.compile(
    r"BIOS|UEFI|管理员密码|用户密码|开机密码|密码|管理员|用户|"
    r"开机|启动|检查|验证|启用|开启|打开|设置|选择|保存|退出|确认|配置|修改|更改|更换|"
    r"进入|登录|选项|操作|步骤|菜单|权限|功能|限制|区别|模式|按键|需要|支持|允许|"
    r"请问|请教|想问|怎么|如何|哪个|哪些|是否|能否|可不可以|可以|以后|之后|以外|之外|"
    r"其他|其它|除了|然后|如果|使用|通过|进行|我|想|要|该|和|或|若|进|里|中|在|用|改|"
    r"按|键|能|的|除|吗|呢|时|后|了|[，,、。？?；; ]", re.I)
_ASSIGNMENT = re.compile(r"密码\s*(?:是(?!否)|为|改成|设为|设置为|等于|[:：=])")


def verified_question(raw, catalog):
    """完整校验。未匹配内容不得删除后继续转发，尤其不允许把密码值误当作型号。"""
    text = unicodedata.normalize("NFKC", raw).strip()
    if len(text) > 320 or not _FIRMWARE.search(text) or _ASSIGNMENT.search(text):
        return ""
    normalized = text.casefold()
    names = [n for n in catalog if normalized.startswith(n.casefold())]
    if len(names) != 1:
        return ""
    name = names[0]
    tail = text[len(name):].strip()
    if not ("密码" in tail and _FIRMWARE.search(tail) and _QUESTION.search(tail) and _ACTION.search(tail)):
        return ""
    words = []
    pos = 0
    while pos < len(tail):
        token = _WORD.match(tail, pos)
        if not token:
            return ""
        words.append(token[0])
        pos = token.end()
    return name + " " + "".join(words)


def _read_question(raw):
    from app.query_process.dialogue.alignment import load_alignment_config
    from kb.milvus_versions import current_versions_readonly
    settings, _ = load_alignment_config()
    with current_versions_readonly(settings) as catalog:
        return verified_question(raw, catalog)


async def firmware_turn(raw, snap, task, dialogue):
    """不进入选购、记忆召回或抽取。禁用网页，原聊天归档沿用现有规则。"""
    from .turn import direct, upgrade
    safe = ""
    if len(raw) <= 320 and _FIRMWARE.search(raw):
        try:
            safe = await asyncio.to_thread(_read_question, raw)
        except (OSError, ValueError, sqlite3.Error) as exc:
            logger.warning("[manual.settings] 目录不可用 | 类型=%s", type(exc).__name__)
    if not safe:
        logger.info("[manual.settings] 分支=拒绝未确认内容")
        reply = direct(upgrade(snap), task, "请勿发送密码或验证码。咨询固件功能时，请只写完整型号和要了解的 BIOS 或 UEFI 设置。")
        return {**reply, "original_query":"", "original_question":""}
    logger.info("[manual.settings] 分支=固件功能 | 禁用记忆和网页")
    clean = dict(snap, pending=None, confirmed_entities=[], version=1)
    result = await dialogue(safe, [], clean, task)
    plan = result.get("retrieval_plan", {})
    enabled = [d for d in plan.get("enabled_directions", []) if d != "web_search"]
    return {**result, "dialogue_state":upgrade(result["dialogue_state"]),
            "memory_context":[], "memory_control":True, "memory_extract":False, "chat_history":[],
            "retrieval_plan":{**plan,"enabled_directions":enabled},
            "original_query":safe, "original_question":safe}
