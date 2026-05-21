import argparse
import json
import os
import time


DEFAULT_BASE_URL = "http://mc-llm-api.dev.mchz.com.cn/v1"
DEFAULT_MODELS = [
    os.getenv("CLASSIFIER_MODEL") or "qwen3.6-27b",
]


def main():
    args = parse_args()
    api_key = os.getenv("DASHSCOPE_API_KEY")
    if not api_key:
        raise SystemExit("DASHSCOPE_API_KEY is not set.")

    client = build_client(
        api_key=api_key,
        base_url=args.base_url,
        timeout_seconds=args.timeout,
        max_retries=args.max_retries,
    )

    for model in args.models:
        result = check_model(
            client=client,
            model=model,
        )
        print_result(result)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Check LLM model availability, latency, and JSON response behavior."
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=DEFAULT_MODELS,
        help="Model names to test.",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("OPENAI_BASE_URL", DEFAULT_BASE_URL),
        help="OpenAI-compatible API base URL.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.getenv("TIMEOUT_SECONDS", "30")),
        help="Request timeout in seconds.",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=int(os.getenv("LLM_MAX_RETRIES", "0")),
        help="OpenAI SDK max retries.",
    )
    return parser.parse_args()


def build_client(api_key, base_url, timeout_seconds, max_retries):
    try:
        import httpx
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError(
            "OpenAI API dependencies are not installed. "
            "Run: pip install -r requirements.txt"
        ) from exc

    base_url = base_url.rstrip("/")
    if not base_url.endswith("/v1"):
        base_url = f"{base_url}/v1"

    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        http_client=httpx.Client(timeout=httpx.Timeout(timeout_seconds, connect=5)),
        max_retries=max(0, max_retries),
    )


def check_model(client, model):
    messages = [
        {
            "role": "system",
            "content": "你是一个接口健康检查助手。只返回一个 JSON 对象，不要输出 Markdown。",
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "task": "Return exactly one JSON object.",
                    "required_output_schema": {
                        "ok": True,
                        "model_seen": model,
                        "message": "short Chinese text",
                    },
                },
                ensure_ascii=False,
            ),
        },
    ]

    started_at = time.perf_counter()
    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
        )
    except Exception as exc:
        return {
            "model": model,
            "ok": False,
            "elapsed_seconds": round(time.perf_counter() - started_at, 2),
            "error": str(exc),
            "content": "",
            "json_ok": False,
        }

    content = response.choices[0].message.content or ""
    return {
        "model": model,
        "ok": True,
        "elapsed_seconds": round(time.perf_counter() - started_at, 2),
        "error": "",
        "content": content.strip(),
        "json_ok": _is_json_object(content),
    }


def print_result(result):
    print("\nLLM Check")
    print(f"model: {result['model']}")
    print(f"ok: {result['ok']}")
    print(f"elapsed_seconds: {result['elapsed_seconds']}")
    print(f"json_ok: {result['json_ok']}")
    if result["error"]:
        print(f"error: {result['error']}")
    if result["content"]:
        print(f"content: {result['content'][:500]}")


def _is_json_object(content):
    try:
        return isinstance(json.loads(content), dict)
    except json.JSONDecodeError:
        return False


if __name__ == "__main__":
    main()
