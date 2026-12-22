from app.providers.openai_http import OpenAIHttpAdapter


class FakeAdapter(OpenAIHttpAdapter):
    """The fake copies OpenAI exactly, so it needs nothing of its own."""
