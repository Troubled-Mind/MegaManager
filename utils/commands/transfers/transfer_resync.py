import json
import os
import subprocess
from database import get_db
from models import File
from utils.rclone_config import rclone_cmd, RCLONE_CONF_PATH, _section_name


def run(args=None):
    """Re-sync a mismatched cloud folder.

    Uses ``rclone copy`` to push any locally-changed files to the cloud
    without touching files that are already correct and without deleting
    anything from the remote.  After the copy the DB sizes (l_folder_size
    and m_folder_size) are updated and the stats cache is invalidated so
    the UI badge refreshes immediately.
    """
    try:
        file_id = int(args)
    except (TypeError, ValueError):
        return {"status": 400, "message": "Invalid file ID"}

    with get_db() as session:
        file = session.query(File).filter(File.id == file_id).first()
        if not file:
            return {"status": 404, "message": f"File #{file_id} not found"}

        if not file.m_account_id or not file.m_path or not file.m_folder_name:
            return {"status": 400, "message": "File has no cloud location recorded"}

        if not file.l_path or not file.l_folder_name:
            return {"status": 400, "message": "File has no local path recorded"}

        m_account_id  = file.m_account_id
        m_path        = file.m_path
        m_folder_name = file.m_folder_name
        l_path        = file.l_path
        l_folder_name = file.l_folder_name

    local_full = os.path.join(l_path, l_folder_name)
    if not os.path.exists(local_full):
        return {"status": 404, "message": f"Local folder not found: {local_full}"}

    section = _section_name(m_account_id)
    remote_path   = f"{m_path}/{m_folder_name}".replace("//", "/")
    remote_target = f"{section}:{remote_path}"

    # Push files that are missing or differ on the remote; never deletes extras.
    copy_result = subprocess.run(
        [rclone_cmd(), "copy", "--config", RCLONE_CONF_PATH, local_full, remote_target],
        capture_output=True, text=True,
    )
    if copy_result.returncode != 0:
        err = copy_result.stderr.strip() or copy_result.stdout.strip()
        return {"status": 500, "message": f"rclone copy failed: {err}"}

    # Measure the new cloud size.
    size_result = subprocess.run(
        [rclone_cmd(), "size", "--config", RCLONE_CONF_PATH, remote_target, "--json"],
        capture_output=True, text=True,
    )
    new_cloud_size = None
    if size_result.returncode == 0:
        try:
            new_cloud_size = json.loads(size_result.stdout).get("bytes")
        except Exception:
            pass

    # Measure current local size (honours the same ignore list as the indexer).
    from utils.commands.files.file_local_index import calculate_folder_size
    new_local_size = calculate_folder_size(local_full)

    with get_db() as session:
        file = session.query(File).filter(File.id == file_id).first()
        if file:
            file.l_folder_size = str(new_local_size)
            if new_cloud_size is not None:
                file.m_folder_size = str(new_cloud_size)
            session.commit()

    from utils.stats_cache import invalidate_and_refresh_async
    invalidate_and_refresh_async()

    if new_cloud_size == new_local_size:
        return {
            "status": 200,
            "message": f"Re-synced #{file_id} — {new_local_size:,} bytes match.",
        }
    else:
        return {
            "status": 200,
            "message": (
                f"Re-synced #{file_id} — local {new_local_size:,} B / "
                f"cloud {new_cloud_size:,} B"
                + (" (still differ — check for local-only files)." if new_cloud_size != new_local_size else ".")
            ),
        }
