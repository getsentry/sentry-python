from openai import OpenAI
from openai.types.chat import ChatCompletion


def create_chat_completion(client: OpenAI, content: str) -> ChatCompletion:
    return client.chat.completions.create(
        model="some-model", messages=[{"role": "user", "content": content}]
    )
