"""Local lexical tokenization and memory ranking. No provider or database imports."""

import re


def terms(text):
    result = set(re.findall(r"[a-z0-9_]+", text.lower()))
    for segment in re.findall(r"[\u3400-\u9fff]+", text):
        if len(segment) > 1:
            result.update(segment[i : i + 2] for i in range(len(segment) - 1))
            result.add(segment)
    return result


def recall(query, memories):
    query_terms = terms(query)
    scored = []
    for memory in memories:
        score = len(query_terms & terms(memory["text"]))
        if query.strip() and query.strip().lower() in memory["text"].lower():
            score += 3
        if score:
            scored.append((score, memory["updated_at"], memory["id"], memory))
    scored.sort(key=lambda item: item[:3], reverse=True)
    return [item[3] for item in scored[:8]]
