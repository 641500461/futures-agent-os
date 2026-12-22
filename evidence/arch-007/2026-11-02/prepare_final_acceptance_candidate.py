"""Assemble completed field facts; task stays pending final independent verdict/scan."""

import json
from pathlib import Path
from datetime import UTC, datetime

B = Path("evidence/arch-007/2026-11-02")
R = Path("evidence/arch-007/review")
o = json.loads((B / "acceptance-draft.json").read_text())
field = json.loads((R / "2026-11-02-final-resumed-field-readonly.json").read_text())
fresh = json.loads((R / "2026-11-02-final-resumed-freshness-readonly.json").read_text())
reports = json.loads((R / "2026-11-02-original-reports-economics-copy-readonly.json").read_text())
resume = json.loads((B / "canonical-resume-completion.json").read_text())
assert all(fresh["checks"].values()) and reports["all_pass"]
assert resume["status"] == "COMPLETED"
assert field["checks"]["canonical_resume_actual_completed"]
o.update(
    updated_at=datetime.now(UTC).isoformat(),
    status="IN_PROGRESS",
    field_status="ACCEPTED_RESUMED_SIMULATION_WITH_TASK_CLOSURE_GATES_PENDING",
    task_complete=False,
    closure_gates={"independent_task_verdict": "PENDING", "final_secret_scan": "PENDING"},
)
for c in o["acceptance_mapping"]:
    c["current_final_field_status"] = "PROVEN_IN_FINAL_READONLY_FIELD_AND_LINKED_FRESHNESS_RECHECK"
    c["evidence"] += [
        "evidence/arch-007/review/2026-11-02-final-resumed-field-readonly.json",
        "evidence/arch-007/review/2026-11-02-final-resumed-freshness-readonly.json",
    ]
    if "final_requirement" in c:
        c["fulfilled_final_requirement"] = c.pop("final_requirement")
    if "no lost review/report" in c["criterion"]:
        c["evidence"] += [
            "evidence/arch-007/review/2026-11-02-original-reports-economics-copy-readonly.json",
            "evidence/arch-007/review/2026-11-02-account-original-column-delta.json",
        ]
        c["facts"] = (
            "All original1499 transfer rows and10 legacy work rows retained. Exact original16 daily/5weekly/1review COPY rows retained; current18daily/6weekly/1review. Original order2/fill2/ledger3 COPY rows identical. Account economic fields unchanged; daily_trading_date alone canonically rolled2026-10-22→2026-11-03; account whole-row byte equality is explicitly not claimed."
        )
    if c["criterion"].startswith("Correct Bot"):
        c["facts"] = (
            "Correct dedicated Bot Oct30 actual26SENT+label correction+WHY established. Nov2 root reports real100-item pull and second77-item partial ACK with failures/expired lease; independent field current134SENT preserves all original99 receipt rows. Other notifications remain durable pending; full-drain/all-pending-SENT not claimed. Pull-only, providerACK/USERREAD unobserved."
        )
    for p in c["evidence"]:
        assert Path(p).exists(), p
o["current_refresh"]["deployed_stage_reported_by_root"] = {
    "producer": "internal-main",
    "generation": 9,
    "state": "ACTIVE",
    "account_paused": False,
    "main_pid": 66125,
    "learning_pid": 67283,
    "delivery_pid": 69165,
    "independent_field_evidence": "evidence/arch-007/review/2026-11-02-final-resumed-field-readonly.json",
}
o["current_refresh"]["note"] = (
    "Final installed exclusive producer and worker state independently read back; no production writes by this author."
)
o["final_field"] = {
    "resume": resume,
    "producer": field["producer"],
    "control": fresh["control"],
    "service": fresh["service"],
    "observed_at": fresh["observed_at"],
    "natural_main": {
        "run_id": field["natural_chain"]["run_id"],
        "origin": field["natural_chain"]["origin"],
        "generation": field["natural_chain"]["pin"]["producer_claim"]["generation"],
        "workflow_outcome": field["natural_chain"]["run_status"],
        "llm_roles": {
            r: {k: t[k] for k in ["status", "provider_status", "receipt_replay", "current_identity"]}
            for r, t in field["natural_chain"]["llm_roles"].items()
        },
        "scope": "Actual natural new-process MARKET workflow whileg8paused, same finalconfig. MainSelect,MarketRegime,MainSynthesize all realproviderCOMPLETED; research outcomeDEFER, no candidate/trade manufactured.",
    },
    "final_full_review": "47checks;46passed, heartbeat sample11.3s beyond10s threshold; no failure hidden. Linked later freshness recheck six checks allpass at22:49:25 confirms RUNNING/freshQ4/g9ACTIVE/unpaused/nooutage.",
    "original_reports_and_economics": "evidence/arch-007/review/2026-11-02-original-reports-economics-copy-readonly.json",
    "account_roll": "Only original-column daily_trading_date2026-10-22→2026-11-03 differs; no account whole-row equality claim.",
    "delivery": "Current134SENT preserves original99rows; durable pending allowed, no automatic Botpoll installed; originaloldroutines remainpaused.",
}
o["field_pending"] = []
o["pending"] = [
    "Independent whole-task acceptance verdict",
    "Final secret scan linked and clear",
    "Only after both closure gates: write COMPLETE acceptance and update ROADMAP/HANDOFF.",
]
o["validation"]["model_switch"] = False
(B / "acceptance-final-candidate.json").write_text(json.dumps(o, indent=2) + "\n")
# Proposed exact repository text kept outside authoritative docs until root authorizes final gates.
road = """- [x] `ARCH-007` 受控切换至内部自治模拟。
  Status: COMPLETE（2026-11-02；内部单生产者切换、旧任务/报告保留、回滚及真实自然Main与canonical恢复通过独立验收）；Depends: ARCH-006。
  Scope: 完成 shadow 对照、稳定账户/决策范围的跨版本单生产者围栏、旧任务处理和配置切换。
  Acceptance: 旧租约和排队提案被围栏拒绝；无重复开仓、无丢失复盘/报告、保护不中断；回滚默认暂停新开仓。
  Evidence: `evidence/arch-007/2026-11-02/acceptance.json` 与最终独立复核。生产0033，internal-main g9ACTIVE/control未暂停，canonical resume 22:45:43 COMPLETED；自然MARKET新版本MainSelect/MarketRegime/Synthesize真实COMPLETED，ownerfacts/JIT正确，研究DEFER无新订单。14角色以当前runner合法重资格，原scope/1手/风险1000/Dec1截止保持；g5→g6→g7暂停回滚及旧1499任务/10work、原16日报5周报1复盘保留，账户经济不变且交易日合法滚动。专属Bot当前134SENT含原99回执，余项durablepending、pull-only；全量送达/providerACK/USERREAD未声称。最终35source冻结make check1275contract及独立定向/现场通过。开发/复核GPT-6.1 Sol/medium，产品Main/low；ARCH008仍PLANNED。
"""
hand = """# ARCH-007 已验收：内部自治模拟已规范恢复（2026-11-02）

ARCH-007 COMPLETE。生产0033，唯一internal-main g9ACTIVE、新config c82c6064…708a971，账户control未暂停、stopfence清除；canonical owner resume于22:45:43 COMPLETED。主66125、learning67283、delivery69165独立运行，22:49:25复核RUNNING/新鲜精确AG Q4/无未关闭中断。自然MARKET 357ebe13…（g8暂停、同最终配置）MainSelect/MarketRegime/Synthesize均实际provider COMPLETED，当前身份与input/receipt可复核，canonical Portfolio/Risk及nested JIT_ON_COMPLETE_INTENT/NOT_EVALUATED正确；研究DEFER，无人为造交易或healthtrue。

本轮runner版本0.165.0-alpha.1.2→0.166.0-alpha.5.1导致旧资格精确身份失配，已用同GPT-6.1 Sol/low、原角色/prompt/schema/tools/预算重新真实资格14项全通过；execution_advisor首providerfailed原回执保留，仅一次同模型有界重试成功。两registry显式同scope激活1440分钟；仍有到期限制，无自动续批/旧trader回退。原AG2612一手、风险1000与Dec1禁开截止未扩。

g5ACTIVE→g6PAUSED_NEW_OPEN→g7ACTIVE全程controlpaused回滚已证，本轮g8PAUSED→g9ACTIVE及canonical恢复独立读回。原1499transfer、10oldwork、16日报/5周报/1复盘及订单2/成交2/账本3原行保留；当前18日报/6周报/1复盘。现金/盈亏/费用等经济不变，账户daily_trading_date合法从10/22滚至11/03，不声称账户整行字节相同。正确专属Bot futures-agent-os（8315d4a6…）本轮真实pull/部分ACK，当前134SENT保留原99回执；余项durablepending，pull-only及providerACK/USERREAD未观测边界保持，旧两例程仍暂停。

验收 `evidence/arch-007/2026-11-02/acceptance.json` 与最终独立任务复核/secret scan；最终35source冻结全仓make check1275contract及独立定向/现场通过。开发与独立复核GPT-6.1 Sol/medium，产品Main/low。ARCH-008仍PLANNED，完整合格交易日及必要现场交易→复盘证据未由007替代。以下历史交接保留。

"""
(B / "proposed-final-document-text.json").write_text(
    json.dumps(
        {
            "status": "PROPOSED_ONLY_DO_NOT_APPLY_UNTIL_TASK_VERDICT_AND_SECRET_SCAN_CLEAR",
            "roadmap_arch007_replacement": road,
            "handoff_prefix": hand,
        },
        indent=2,
        ensure_ascii=False,
    )
    + "\n"
)
print("Final candidate remains IN_PROGRESS; authoritative docs unchanged")
