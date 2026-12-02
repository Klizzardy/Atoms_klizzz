"""Shared job transitions. Callers lock the project before locking a job."""

import secrets


def enqueue(cur, project_id, kind, prompt, base_version_id, expected_current_version_id):
    jid = secrets.token_hex(13)
    cur.execute(
        """INSERT INTO generation_jobs
             (public_id, project_id, kind, prompt, base_version_id,
              expected_current_version_id, status)
           VALUES (%s,%s,%s,%s,%s,%s,'queued')""",
        (jid, project_id, kind, prompt, base_version_id, expected_current_version_id),
    )
    return jid


def cancel_locked_job(cur, job, project):
    """Finish cancellation and enqueue the replacement in the same transaction."""
    prompt, base = job["replacement_prompt"], job["replacement_base_version_id"]
    cur.execute(
        """UPDATE generation_jobs
           SET status='cancelled', finished_at=NOW(), replacement_prompt=NULL,
               replacement_base_version_id=NULL WHERE id=%s""",
        (job["id"],),
    )
    if job["status"] == "running":
        cur.execute("UPDATE projects SET session_id=NULL WHERE id=%s", (project["id"],))
    if prompt is None:
        return None
    return enqueue(cur, project["id"], "modify" if base is not None else "generate",
                   prompt, base, project["current_version_id"])
