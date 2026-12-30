from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from futures_agent_os.channel_gateway.contracts import InboundEvent
from futures_agent_os.channel_gateway.feishu_main_conversation import FeishuMainConversation, is_reanalysis


@pytest.mark.parametrize(
    "question",
    [
        "请重新分析铁矿石，哪个证据最关键？",
        "重新分析铁矿石",
        "铁矿石重新分析一下",
        "我没看懂，请重新研判生猪",
        "/main DCE.I2701",
        "你能重新分析吗？",
    ],
)
def test_explicit_main_requests(question):
    assert is_reanalysis(question)


@pytest.mark.parametrize(
    "question",
    [
        "重新分析的结果是什么？",
        "你重新分析了吗？",
        "重新分析了什么？",
        "重新分析有什么结论？",
        "重新分析怎么样了？",
        "重新分析如何了？",
        "为什么没有重新分析？",
        "别重新分析，直接解释旧记录",
        "关于重新分析，我想知道上一次结果",
    ],
)
def test_fact_questions_do_not_invoke_main(question):
    assert not is_reanalysis(question)


def test_only_the_mapped_private_chat_can_ingest():
    store = Mock()
    channel = FeishuMainConversation(store, Mock(), Mock(), actor_id="ou_owner", conversation_id="oc_dm", aliases={})
    for actor, chat, chat_type in (
        ("ou_other", "oc_dm", "p2p"),
        ("ou_owner", "oc_group", "p2p"),
        ("ou_owner", "oc_dm", "group"),
    ):
        channel.ingest(
            InboundEvent("feishu", "ignored", actor, chat, "message", {"chat_type": chat_type}, datetime.now(UTC))
        )
    event = InboundEvent("feishu", "accepted", "ou_owner", "oc_dm", "message", {"chat_type": "p2p"}, datetime.now(UTC))
    channel.ingest(event)
    store.ingest.assert_called_once_with(event)
