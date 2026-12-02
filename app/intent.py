"""Cheap intent guard for the Atoms workbench.

Plan A: obvious conversational prompts get a canned reply instead of being
enqueued as app-generation jobs.  This is deliberately rule-based: when in
doubt, return "generate".  It is not a general chat classifier.
"""

from __future__ import annotations

import re

TRAILING = " \t\r\n？?！!。.~～"

_EXACT = [
    re.compile(pattern, re.I) for pattern in (
        r"你是谁(啊|呀|呢)?|你叫什么(名字)?(啊|呀|呢)?|你是什么(啊|呀|呢)?|介绍一下你自己",
        r"你是(AI|ai|机器人|真人|GPT|gpt|ChatGPT|chatgpt)(吗|嘛)?|谁开发的你|谁做的你|"
        r"你的名字是什么|你是谁做的|你是哪家公司做的|你是什么公司的|你是哪个公司的|"
        r"你背后是谁|谁创造了你",
        r"你(是什么|用的什么|用的哪种)(大)?模型(啊|呀|呢)?|你用的是哪个模型|用的哪个模型|"
        r"你多大了|你几岁|你从哪里来|你住哪里",
        r"你是男是女|你是男的女的|你是男生还是女生|你有女朋友吗|你有男朋友吗|"
        r"你结婚了吗|你爱我吗|你喜欢我吗",
        r"你能做什么(啊|呀|呢)?|你会什么(啊|呀|呢)?|你能干啥|你可以做什么|"
        r"你是做什么的|你是干什么的|你会做些什么|你能做些什么|你能做点什么|"
        r"你会做点什么|你会干什么|你有什么功能|支持什么功能|有哪些功能",
        r"怎么用(啊|呀|呢)?|如何使用|使用说明|帮助|help|who are you|what can you do|"
        r"怎么联系你|联系方式|怎么用这个工具|这个怎么用|怎么使用|怎么开始|怎么玩|"
        r"怎么生成|如何生成|怎么做|怎么弄|能生成什么|可以生成什么|支持生成什么|"
        r"都能做什么|你支持什么|支持什么|有没有教程|有教程吗",
        r"怎么下载|如何下载|下载在哪|怎么预览|如何预览|怎么修改|如何修改|"
        r"怎么回滚|如何回滚|怎么导出|如何导出|怎么保存|如何保存",
        r"(你好|您好|嗨|hi|hello|在吗|早上好|晚上好|晚安|再见|拜拜)(啊|呀|呢|啦)?",
        r"(谢谢|感谢|多谢|thanks|thank you|麻烦你了|辛苦了)(啦|了|你)?",
        r"对不起|抱歉|不好意思|没事|没关系",
        r"(好的|嗯|嗯嗯|哦|哦哦|知道了|明白了|收到|可以|行|好好|好嘞|不错|厉害|"
        r"真的吗|是吗|哈哈|哈哈哈|呵呵|笑死|笑死我了|太搞笑了|离谱|绝了|"
        r"你说呢|你觉得呢|666|牛|牛啊|牛逼|牛批|ok|okay|emmm?)(啊|呀|呢|啦)?",
        r"不用了|算了",
    )
]

_GENERATION = re.compile(
    r"(页面|网页|应用|网站|界面|前端|HTML|CSS|JS|JavaScript|组件|布局|样式|"
    r"主题|颜色|按钮|表单|表格|图表|仪表盘|博客|首页|计算器|游戏|工具|功能|"
    r"标题|导航|弹窗|上传|下载|登录|注册|搜索|筛选|排序|导出|导入|"
    r"做|生成|创建|实现|搭建|设计|改|修改|加|删除|换成|变成)",
    re.I,
)
_SMALL_TALK = re.compile(
    r"(今天天气|明天天气|气温|下雨|现在几点|今天几号|今天星期几|星期几|"
    r"讲个笑话|说个笑话|你吃饭了吗|你吃了吗|你睡了吗|在干嘛|干嘛呢|忙吗|有空吗|"
    r"你好吗|最近怎么样|过得怎么样|我累了|好累|很难过|不开心|陪我聊|聊聊天|闲聊|"
    r"然后呢|真的吗|你累吗)"
)
_OUT_OF_SCOPE = re.compile(
    r"(脚本|后端|数据库|SQL|Python|Java|C\+\+|翻译|写文章|写邮件|作文|写诗|"
    r"小说|文案|爬虫|算法题|命令行|接口文档|API)",
    re.I,
)
_BILLING = re.compile(r"(收费吗|免费吗|多少钱|怎么收费|价格|费用|额度)", re.I)
_SPLIT = re.compile(r"[，,、；;！!。.？?\s]+")

HOME_REPLY = (
    "我是 Atoms，一个把需求生成网页应用的工作台。"
    "请直接描述你想做的应用，例如“做一个摩旅费用计算器”。"
)
PROJECT_REPLY = (
    "我是 Atoms 的构建助手。"
    "你可以直接说要改哪里，例如“把标题改成深色”“加一个导出按钮”。"
)
OUT_OF_SCOPE_REPLY = (
    "我只负责生成和修改网页应用，不写后端脚本，也不做通用问答。"
    "你可以描述想要的页面，例如“做一个登录页”。"
)
BILLING_REPLY = "费用和使用方式请以站主说明为准；我只负责生成和修改网页应用。"


def _only_chat(text: str) -> bool:
    parts = [part for part in _SPLIT.split(text) if part]
    if not parts:
        return False
    return all(any(pattern.fullmatch(part) for pattern in _EXACT) for part in parts)


def classify_prompt(prompt: str) -> str:
    """Return ``chat``, ``out_of_scope`` or ``generate``.

    Exact chat phrases win over generation words, so "你能做什么" is chat while
    anything containing a concrete app request is always generated.
    """
    text = str(prompt or "").strip()
    if not text:
        return "generate"
    core = text.rstrip(TRAILING)
    if any(pattern.fullmatch(core) for pattern in _EXACT) or _only_chat(core):
        return "chat"
    if len(text) > 120:
        return "generate"
    if _GENERATION.search(text):
        return "generate"
    if _BILLING.search(text):
        return "billing"
    if _OUT_OF_SCOPE.search(text):
        return "out_of_scope"
    if _SMALL_TALK.search(text):
        return "chat"
    if len(text) <= 40 and text.endswith(("?", "？")):
        return "chat"
    return "generate"


def chat_reply(kind: str, in_project: bool = False) -> str:
    if kind == "out_of_scope":
        return OUT_OF_SCOPE_REPLY
    if kind == "billing":
        return BILLING_REPLY
    return PROJECT_REPLY if in_project else HOME_REPLY
