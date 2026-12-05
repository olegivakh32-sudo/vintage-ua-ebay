# P097 analysis admission

The candidate uses one environment tag per reviewed worker release and one signed grant per approved job. A release approval and a paid-job approval are separate. The stable tag must be pinned to the reviewed SHA at the broker. The worker must verify GitHub OIDC and the protected environment before accepting a job.

Provision the owner's Ed25519 public key as trusted deployment configuration. Keep the signing key under the owner's control. Attach the detached signature and exact JSON bytes to the private transport manifest. The signed fields bind audience, UUID, lot, archive SHA-256, worker revision, maximum USD and expiration. Maximum validity is seven days. The signed limit must be at most $0.93.

Verify the grant before provider preflight. Use the smaller of its cap and the configured product cap for the adaptive plan. Reserve it through `reserve_grant` only after the exact plan fits and before any generation request. GitHub creates one deterministic ref for the grant UUID. Existing refs and ambiguous provider responses must fail closed. Protect the reservation ref namespace against update and deletion by operators and preserve the prior P094/P096 reservation refs. No publisher credentials belong in the analysis worker.

This branch contains the verifier and atomic reservation client. Deployment requires a trusted public key, the release allowlist, protected reservation refs and private manifest integration. The production broker and paid workflow retain their existing gates.
