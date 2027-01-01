"""Traces over OTLP. A call is one trace. Pipecat makes its spans: the conversation, each
turn, and each reply and tool call of the voice model. httpx and httpx2 make a span for
each request to Druks, which continues the trace. Each span crosses one privacy boundary on
its way to the collector."""

import os
from collections.abc import Sequence

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor, HTTPXClientInstrumentor
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

# What a span may carry out of the process: identifiers, times, and counts.
ATTRIBUTES = frozenset(
    {
        "conversation.id",
        "gen_ai.request.model",
        "gen_ai.response.time_to_first_chunk",
        "gen_ai.tool.name",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "http.method",
        "http.status_code",
        "llm.interrupted",
        "tool.cancelled",
        "turn.duration_seconds",
        "turn.number",
        "turn.user_bot_latency_seconds",
        "turn.was_interrupted",
    }
)


# The libraries whose spans leave. The name of a span is text of its library. These put
# in it the method of a request and the name of a tool, and no word of a call.
SCOPES = frozenset(
    {
        "calls.app",
        "mcp-python-sdk",
        "opentelemetry.instrumentation.httpx",
        "pipecat",
        "pipecat.turn",
    }
)


def init_tracing() -> None:
    """Send traces to the collector that ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`` names.
    Without it, the server makes no provider and Pipecat records no span."""
    if os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        resource = Resource.create({"service.name": "druks-calls"})
        # The provider sends the last batch when Python exits. A server that a signal
        # ends before that loses the batch.
        provider = sdk_trace.TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(PrivacyBoundary(OTLPSpanExporter())))
        # Pipecat makes its spans on the global provider.
        trace.set_tracer_provider(provider)
        # The events of a call go to Druks on httpx, and its tools on httpx2.
        HTTPXClientInstrumentor().instrument(tracer_provider=provider)
        HTTPX2ClientInstrumentor().instrument(tracer_provider=provider)


class PrivacyBoundary(SpanExporter):
    """Export only what the operator lets leave the process. Pipecat puts the words of
    the caller and of the model, the prompt, and the arguments and the result of each
    tool on its spans, and httpx puts the URL of each request on its span. None of them
    leaves, and no error text. No span of another library leaves."""

    def __init__(self, exporter: SpanExporter) -> None:
        self.exporter = exporter

    def export(self, spans: Sequence[sdk_trace.ReadableSpan]) -> SpanExportResult:
        return self.exporter.export(
            [
                sdk_trace.ReadableSpan(
                    name=span.name,
                    context=span.context,
                    parent=span.parent,
                    resource=span.resource,
                    attributes={
                        key: value for key, value in span.attributes.items() if key in ATTRIBUTES
                    },
                    kind=span.kind,
                    # Pipecat describes the error of a tool with the tool's own words.
                    status=trace.Status(span.status.status_code),
                    start_time=span.start_time,
                    end_time=span.end_time,
                    instrumentation_scope=span.instrumentation_scope,
                )
                for span in spans
                if span.instrumentation_scope.name in SCOPES
            ]
        )

    def shutdown(self) -> None:
        self.exporter.shutdown()
