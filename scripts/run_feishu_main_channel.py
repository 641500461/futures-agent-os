#!/usr/bin/env python3
"""Run the private Feishu application channel against a separate transport database."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.channel_gateway.config import GatewayConfig
from futures_agent_os.channel_gateway.durable import OutboxWorker, PostgresGatewayStore
from futures_agent_os.channel_gateway.feishu import FeishuLongConnectionAdapter
from futures_agent_os.channel_gateway.feishu_main_activity import FeishuMainActivityProjector
from futures_agent_os.channel_gateway.feishu_main_conversation import FeishuMainConversation
from futures_agent_os.channel_gateway.feishu_main_night import FeishuNightObservationProjector
from futures_agent_os.channel_gateway.feishu_main_push import FeishuMainPushProjector
from futures_agent_os.channel_gateway.lh_i_operator_overview import validate_config
from run_local_gateway import StateDirectoryLock


def _report(code: str) -> None:
    print(code, file=sys.stderr, flush=True)


def run(credentials_path: Path, routing_path: Path, state_directory: Path) -> int:
    credentials = GatewayConfig.from_file(credentials_path)
    credentials.validate()
    routing = json.loads(routing_path.read_text())
    conversation_id, actor_id = routing["chat_id"], routing["actor_id"]
    if conversation_id != routing["verified_private_chat_id"] or not conversation_id.startswith("oc_"):
        raise ValueError("EXACT_FEISHU_DM_REQUIRED")
    if not actor_id.startswith("ou_"):
        raise ValueError("EXACT_FEISHU_ACTOR_REQUIRED")
    installed = Path(routing["installed_runtime"])

    def load_config():
        config = json.loads(installed.read_text())
        validate_config(config)
        if (config["account_id"], config["decision_scope"]) != (routing["account_id"], routing["decision_scope"]):
            raise ValueError("INSTALLED_DM_SIMULATION_SCOPE_CHANGED")
        return config

    load_config()
    source = create_engine(
        routing["source_database_url"],
        pool_pre_ping=True,
        hide_parameters=True,
        pool_timeout=5,
        connect_args={"connect_timeout": 5, "options": "-c default_transaction_read_only=on"},
    )
    queue = create_engine(
        routing["queue_database_url"],
        pool_pre_ping=True,
        hide_parameters=True,
        pool_timeout=5,
        connect_args={"connect_timeout": 5},
    )
    try:
        with StateDirectoryLock(state_directory), source.connect() as origin, queue.connect() as transport:
            source_db = origin.execute(text("SELECT current_database()")).scalar_one()
            queue_db = transport.execute(text("SELECT current_database()")).scalar_one()
            queue_version = transport.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            if source_db == queue_db or queue_version != "0039_arch008_feishu_private":
                raise ValueError("EXACT_SEPARATE_TRANSPORT_DATABASE_REQUIRED")
            active = transport.execute(
                text("""SELECT external_actor_id,external_conversation_id
                FROM fao.gateway_identity_map WHERE channel='feishu' AND active""")
            ).all()
            if active != [(actor_id, conversation_id)]:
                raise ValueError("EXACT_PRIVATE_OPERATOR_MAPPING_REQUIRED")
            origin.rollback()
            transport.rollback()
            return _serve(credentials, source, queue, load_config, routing)
    finally:
        source.dispose()
        queue.dispose()


def _serve(credentials, source, queue, load_config, routing) -> int:
    recipient = routing["chat_id"]
    first_summary_since = routing.get("activity_bootstrap_since")
    activity_bootstrap = datetime.fromisoformat(first_summary_since) if first_summary_since else None
    observation = routing.get("night_observation")
    night = (
        FeishuNightObservationProjector(source, queue, load_config(), recipient, observation) if observation else None
    )
    store = PostgresGatewayStore(queue, require_identity_mapping=True)
    conversation = FeishuMainConversation(
        store,
        source,
        load_config,
        actor_id=routing["actor_id"],
        conversation_id=recipient,
        aliases=routing.get("aliases", {}),
    )
    adapter = FeishuLongConnectionAdapter(
        credentials.feishu_app_id,
        credentials.feishu_app_secret,
        verification_token=credentials.feishu_verification_token,
        encrypt_key=credentials.feishu_encrypt_key,
        domain=credentials.feishu_domain,
        fixture_mode=False,
    )
    adapter.bind_sinks(event_sink=conversation.ingest)
    delivery = OutboxWorker(
        store, {"feishu": adapter}, "feishu-main-send", conversation_id=recipient, capture_provider_receipt=True
    )
    stop = threading.Event()
    adapter_done = threading.Event()

    def run_adapter() -> None:
        try:
            adapter.start()
        except BaseException:
            _report("FEISHU_MAIN_SDK_FAILED")
        finally:
            adapter_done.set()

    def loop(job: Callable[[], object], interval: float, name: str) -> None:
        failed = False
        while not stop.is_set():
            try:
                job()
            except Exception:
                if not failed:
                    _report(name + "_DEGRADED")
                failed = True
            else:
                if failed:
                    _report(name + "_RECOVERED")
                failed = False
            stop.wait(interval)

    def project() -> int:
        return FeishuMainPushProjector(source, queue, load_config(), recipient, routine_decisions=False).run_once()

    def summarize_activity() -> int:
        if night is not None and night.pending():
            return 0
        return FeishuMainActivityProjector(
            source,
            queue,
            load_config(),
            recipient,
            bootstrap_since=activity_bootstrap,
            daily_recap_at=(15, 10),
        ).run_once()

    def send() -> None:
        store.recover_expired()
        for result in delivery.run_once(limit=1):
            if result != "DELIVERED":
                _report("FEISHU_MAIN_SEND_" + result)

    adapter_thread = threading.Thread(target=run_adapter, name="feishu-main-sdk", daemon=True)
    inbound_thread = threading.Thread(
        target=loop, args=(conversation.run_once, 0.5, "FEISHU_MAIN_QUESTIONS"), daemon=True
    )
    source_thread = threading.Thread(target=loop, args=(project, 5, "FEISHU_MAIN_SOURCE"), daemon=True)
    activity_thread = threading.Thread(target=loop, args=(summarize_activity, 30, "FEISHU_MAIN_ACTIVITY"), daemon=True)
    sender_thread = threading.Thread(target=loop, args=(send, 1, "FEISHU_MAIN_DELIVERY"), daemon=True)
    monitor_thread = threading.Thread(
        target=loop, args=(store.escalate_overdue_notifications, 30, "FEISHU_MAIN_MONITOR"), daemon=True
    )
    workers = [adapter_thread, inbound_thread, source_thread, activity_thread, sender_thread, monitor_thread]
    if night is not None:
        workers.append(threading.Thread(target=loop, args=(night.run_once, 5, "FEISHU_MAIN_NIGHT"), daemon=True))

    def terminate(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    _report("FEISHU_MAIN_CHANNEL_STARTING")
    for worker in workers:
        worker.start()
    try:
        while not stop.wait(0.5):
            if adapter_done.is_set():
                _report("FEISHU_MAIN_SDK_EXITED")
                return 70
        return 0
    finally:
        stop.set()
        adapter.stop()
        for worker in workers:
            worker.join(timeout=1)


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("futures_agent_os.channel_gateway.feishu_main_conversation").setLevel(logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", required=True, type=Path)
    parser.add_argument("--routing", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        return run(args.credentials, args.routing, args.state_dir)
    except Exception:
        _report("FEISHU_MAIN_CHANNEL_START_FAILED")
        return 70


if __name__ == "__main__":
    raise SystemExit(main())
