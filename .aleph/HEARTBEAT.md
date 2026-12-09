# HEARTBEAT.md
5 checks deterministas (<3s, 0 LLM calls en SILENT_OK):
1. [P0] Capa 0 SHA-256 (`compute_boundary_manifest`).
2. [P1] Remote `/healthz` HTTP 200.
3. [P1] Wiki `lint_vault` (raw/contradictions/broken links).
4. [P2] Beads DAG leases expirados o tareas listas.
5. [P2] Instintos `>=0.80` listos para promoción.
