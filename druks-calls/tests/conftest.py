import pytest
from calls.tracing import init_tracing
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@pytest.fixture(scope="session", autouse=True)
def sent_spans():
    """Every span that the server sends in the tests. A process keeps its first provider,
    so the tests share this one."""
    sent_spans = InMemorySpanExporter()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://collector.test/v1/traces")
        patch.setattr("calls.tracing.OTLPSpanExporter", lambda: sent_spans)
        init_tracing()
    return sent_spans


@pytest.fixture
def collector(sent_spans):
    """The spans that the server sends in one test."""
    # The provider holds the spans of the tests before this one until it sends them.
    trace.get_tracer_provider().force_flush()
    sent_spans.clear()
    return sent_spans
