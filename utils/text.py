from functools import lru_cache, partial

import tiktoken


@lru_cache(maxsize=None)
def get_tokenizer(model: str):
    try:
        encoding = tiktoken.encoding_for_model(model)
    except Exception:
        try:
            encoding = tiktoken.get_encoding("cl100k_base")
        except Exception:
            # Encodings are downloaded on first use, so this fails offline.
            return None

    # Files and messages may contain text such as "<|endoftext|>". Count it as
    # ordinary text: by default tiktoken raises an error instead.
    return partial(encoding.encode, disallowed_special=())


def count_tokens(text: str, model: str = "gpt-4") -> int:
    tokenizer = get_tokenizer(model)

    if tokenizer:
        return len(tokenizer(text))

    return estimate_tokens(text)


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def truncate_text(
    text: str,
    model: str,
    max_tokens: int,
    suffix: str = "\n... [truncated]",
    preserve_lines: bool = True,
):
    current_tokens = count_tokens(text, model)
    if current_tokens <= max_tokens:
        return text

    suffix_tokens = count_tokens(suffix, model)
    target_tokens = max_tokens - suffix_tokens

    if target_tokens <= 0:
        return suffix.strip()

    if preserve_lines:
        return _truncate_by_lines(text, target_tokens, suffix, model)
    else:
        return _truncate_by_chars(text, target_tokens, suffix, model)


def truncate_middle(text: str, max_chars: int) -> str:
    """Keep the start and the end: errors and test results come last."""
    if len(text) <= max_chars:
        return text

    half = max_chars // 2
    head, tail = text[:half], text[-half:]

    # Cut between lines, unless that would throw away most of what was kept.
    head_end = head.rfind("\n")
    if head_end >= half // 2:
        head = head[:head_end]
    tail_start = tail.find("\n")
    if 0 <= tail_start < half // 2:
        tail = tail[tail_start + 1 :]

    left_out = len(text) - len(head) - len(tail)
    return f"{head}\n... [{left_out:,} characters left out] ...\n{tail}"


def _truncate_by_lines(text: str, target_tokens: int, suffix: str, model: str) -> str:
    lines = text.split("\n")
    result_lines: list[str] = []
    current_tokens = 0

    for line in lines:
        line_tokens = count_tokens(line + "\n", model)
        if current_tokens + line_tokens > target_tokens:
            break
        result_lines.append(line)
        current_tokens += line_tokens

    if not result_lines:
        # Fall back to character truncation if no complete lines fit
        return _truncate_by_chars(text, target_tokens, suffix, model)

    return "\n".join(result_lines) + suffix


def _truncate_by_chars(text: str, target_tokens: int, suffix: str, model: str) -> str:
    # Binary search for the right length
    low, high = 0, len(text)

    while low < high:
        mid = (low + high + 1) // 2
        if count_tokens(text[:mid], model) <= target_tokens:
            low = mid
        else:
            high = mid - 1

    return text[:low] + suffix
