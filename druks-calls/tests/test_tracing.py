from calls.tracing import PrivacyBoundary
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def test_a_span_leaves_with_its_times_and_without_the_words_of_the_call():
    collector = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(PrivacyBoundary(collector)))

    with provider.get_tracer("pipecat").start_as_current_span("llm_response") as span:
        span.set_attribute("input", "My tooth hurts.")
        span.set_attribute("output", "When can you come in?")
        span.set_attribute("gen_ai.response.time_to_first_chunk", 0.5)
        span.record_exception(ValueError("No visit for +15550000001."))
        span.set_status(trace.Status(trace.StatusCode.ERROR, "No visit on 2027-01-04."))

    (sent,) = collector.get_finished_spans()
    assert dict(sent.attributes) == {"gen_ai.response.time_to_first_chunk": 0.5}
    assert not sent.events
    assert sent.status.status_code is trace.StatusCode.ERROR
    assert not sent.status.description


def test_a_span_of_the_mcp_client_leaves_with_its_name_alone():
    collector = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(PrivacyBoundary(collector)))
    tracer = provider.get_tracer("mcp-python-sdk")

    with tracer.start_as_current_span("MCP send tools/call a_tool") as span:
        span.set_attribute("jsonrpc.request.id", "7")

    (sent,) = collector.get_finished_spans()
    assert sent.name == "MCP send tools/call a_tool"
    assert not sent.attributes


def test_a_span_of_another_library_does_not_leave():
    collector = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(PrivacyBoundary(collector)))

    with provider.get_tracer("a-library").start_as_current_span("My tooth hurts."):
        pass

    assert not collector.get_finished_spans()
