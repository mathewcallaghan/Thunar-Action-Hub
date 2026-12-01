import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from thunar_action_hub.core.disabled_store import DisabledActionStore
from thunar_action_hub.core.models import Action, DisabledActionRecord
from thunar_action_hub.storage.backup_service import _atomic_write_bytes as backup_atomic_write
from thunar_action_hub.storage.deployer import _atomic_write_bytes as deploy_atomic_write
from thunar_action_hub.storage.packager import ActionPackager


def test_concurrent_atomic_writes_across_threads_have_no_collisions(tmp_path: Path) -> None:
    workers = 8
    rounds = 4

    # 1. Concurrent backup_service._atomic_write_bytes on the same target path.
    uca_target = tmp_path / "uca.xml"
    expected_payloads = {
        f"<actions><item>{tid}-{rnd}</item></actions>".encode()
        for tid in range(workers)
        for rnd in range(rounds)
    }
    barrier_1 = threading.Barrier(workers)

    def _write_backup_bytes(tid: int) -> None:
        barrier_1.wait()
        for rnd in range(rounds):
            payload = f"<actions><item>{tid}-{rnd}</item></actions>".encode()
            backup_atomic_write(uca_target, payload)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_write_backup_bytes, range(workers)))

    assert uca_target.read_bytes() in expected_payloads
    assert list(tmp_path.glob(".tmp_*")) == []

    # 2. Concurrent DisabledActionStore.save on the same JSON file.
    store_path = tmp_path / "disabled_actions.json"
    barrier_2 = threading.Barrier(workers)

    def _write_store(tid: int) -> None:
        store = DisabledActionStore(path=store_path)
        barrier_2.wait()
        for rnd in range(rounds):
            rec = DisabledActionRecord(
                action=Action(
                    unique_id=f"{tid}-{rnd}",
                    name=f"Disabled {tid}-{rnd}",
                    command=f"echo {tid}-{rnd}",
                    enabled=False,
                ),
                insert_after_id=None,
                relative_index=0,
            )
            store.save([rec])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_write_store, range(workers)))

    loaded_records = DisabledActionStore(path=store_path).load()
    assert len(loaded_records) == 1
    assert list(tmp_path.glob(".tmp_*")) == []

    # 3. Concurrent deployer._atomic_write_bytes on the same executable script.
    script_target = tmp_path / "deployed.sh"
    script_payloads = {
        f"#!/bin/sh\necho {tid}-{rnd}\n".encode()
        for tid in range(workers)
        for rnd in range(rounds)
    }
    barrier_3 = threading.Barrier(workers)

    def _write_deploy(tid: int) -> None:
        barrier_3.wait()
        for rnd in range(rounds):
            payload = f"#!/bin/sh\necho {tid}-{rnd}\n".encode()
            deploy_atomic_write(script_target, payload, mode=0o755)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_write_deploy, range(workers)))

    assert script_target.read_bytes() in script_payloads
    assert (script_target.stat().st_mode & 0o777) == 0o755
    assert os.access(script_target, os.X_OK)
    assert list(tmp_path.glob(".tmp_*")) == []

    # 4. Concurrent ActionPackager._write_archive_atomically on the same archive path.
    archive_target = tmp_path / "bundle.uca.tar.gz"
    packager = ActionPackager()
    barrier_4 = threading.Barrier(workers)

    def _write_archive(tid: int) -> None:
        barrier_4.wait()
        for rnd in range(rounds):
            act = Action(unique_id=f"arc-{tid}-{rnd}", name="Arc", command="echo ok")
            packager.export_bundle([act], archive_target)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_write_archive, range(workers)))

    inspected = packager.inspect_archive(archive_target)
    assert len(inspected.bundle.actions) == 1
    assert list(tmp_path.glob(".tmp_*")) == []
