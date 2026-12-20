# Class-Flow Engine Empirical Invariants

Operational invariants verified through end-to-end multi-stage `patchwork_os.class_flow` pipelines:

1. **Bound actor `put_obj()`**: Inside a `FunctionStep`, the actor already carries its bound producer identity. Do not pass a redundant manual `producer=` keyword argument to `actor.put_obj()`.
2. **Owner-only cross-process envelope directory (`0o700`)**: `CrossProcessEnvelope` enforces strict owner-only directory permissions (`chmod 0o700` on POSIX) for `artifact_dir`. Group- or world-readable directories fail closed to prevent local artifact tampering.
3. **Deterministic artifact hashing**: Every cross-process artifact envelope records SHA-256 hashes of serialized payloads so downstream consumers detect silent truncation or schema drift immediately.
4. **Strict numeric formatting for legacy engineering solvers**: When exporting fixed-width text decks (e.g., finite-element bulk data cards), format floating-point fields with an explicit decimal point (`210000.0`, `0.3`) rather than bare integers so strict fixed-field parsers do not reject material or coordinate cards.
5. **Explicit envelope codec or serializer**: `FlowContext.export_envelope(key, serializer=..., codec=...)` requires either a registered codec for the object's type or an explicit `serializer` and `codec` label; unencoded Python objects fail closed with `TypeError`.
