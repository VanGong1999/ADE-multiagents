"""Benchmark Arena API (FR-20.9): tenant admins import evaluation reports; readers compare conditions of
one frozen manifest (quality/cost axes, Pareto front, paired CIs, rerun command)."""

from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request

from omniocr.api.errors import ApiError
from omniocr.evaluation.arena import MAX_REPORT_BYTES, ArenaError, BenchmarkStore, view
from omniocr.identity.service import authorize

QualityAxis = Literal["field_em", "critical_em", "teds", "grounded_f1"]
CostAxis = Literal["latency_p50", "latency_p95", "invocations"]


def _err(exc: ArenaError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail or exc.code)


def register(app: FastAPI, store: BenchmarkStore, Scope: Any) -> None:  # noqa: N803 - dependency alias
    @app.post("/api/v1/benchmarks", status_code=201)
    async def import_benchmark(scope: Scope, request: Request) -> dict[str, Any]:
        authorize(scope, "benchmarks:import")
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_REPORT_BYTES):
            raise ApiError(413, "REPORT_TOO_LARGE", "report exceeds the size limit")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_REPORT_BYTES:
                raise ApiError(413, "REPORT_TOO_LARGE", "report exceeds the size limit")
        try:
            return store.put(scope.tenant_id, bytes(body))
        except ArenaError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/benchmarks")
    def list_benchmarks(scope: Scope) -> dict[str, Any]:
        authorize(scope, "benchmarks:read")
        return {"benchmarks": store.list(scope.tenant_id)}

    @app.get("/api/v1/benchmarks/{benchmark_id}")
    def arena(
        scope: Scope,
        benchmark_id: str,
        quality: Annotated[QualityAxis, Query()] = "field_em",
        cost: Annotated[CostAxis, Query()] = "latency_p50",
    ) -> dict[str, Any]:
        authorize(scope, "benchmarks:read")
        try:
            return {"benchmark_id": benchmark_id} | view(
                store.get(scope.tenant_id, benchmark_id), quality, cost
            )
        except ArenaError as exc:
            raise _err(exc) from exc
