# -*- coding: utf-8 -*-
"""Чи знає мовна модель факти TreadsKB без доступу до бази (розділ 3.3 статті).

    python kb_quiz.py            перевірити записані відповіді моделі
    python kb_quiz.py questions  показати 120 запитань

Запитання: до якого з двох протилежних наслідків веде причина, A чи B. Відповіді дала Claude 2026-12-27
за один прогін; їй заборонили відкривати інші файли, шукати й користуватись Інтернетом.
"""
import random
import sys
from pathlib import Path

ANSWERS = ("ABABBBBBABAABABBBBABBABBABAAAABBABBBAAABBBAAAABBAAAAAAABBBABBAAABAABBAAAABBBAABBBABABABBBBBBABBAABBABABB"
           "AAAAABBAABAABBAB")
KB = Path(__file__).resolve().parent / "kb" / "assertedFacts.csv"


def questions():
    """[(причина, (наслідок A, наслідок B), правильна буква)]"""
    facts = [[x.strip().replace("Base\\", "").replace("Фактор\\", "") for x in line.split(";")]
             for line in KB.read_text(encoding="cp1251").splitlines() if line.strip()]
    opposite = {}
    for a, relation, b in facts:
        if relation == "Not":
            opposite.setdefault(a, set()).add(b)
            opposite.setdefault(b, set()).add(a)
    causes = {(a, b) for a, relation, b in facts if relation == "isCause"}
    rnd, out = random.Random(1), []
    for a, b in sorted(causes):
        for other in sorted(opposite.get(b, ())):
            if (a, other) not in causes:  # суперечливі факти пропускаємо
                pair = [b, other]
                rnd.shuffle(pair)
                out.append((a, pair, "AB"[pair.index(b)]))
                break
    rnd.shuffle(out)
    return random.Random(7).sample(out, 120)


def wilson(k, n, z=1.96):
    """95 % довірчий інтервал частки."""
    p, d = k / n, 1 + z * z / n
    half = z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5
    return (p + z * z / (2 * n) - half) / d, (p + z * z / (2 * n) + half) / d


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    quiz = questions()
    if sys.argv[1:] == ["questions"]:
        for i, (a, pair, _) in enumerate(quiz, 1):
            print(f"{i}. {a} -> A) {pair[0]}  B) {pair[1]}")
    else:
        right = sum(x == q[2] for x, q in zip(ANSWERS, quiz, strict=True))
        low, high = wilson(right, len(quiz))
        print(f"правильних {right} з {len(quiz)} ({right / len(quiz):.0%}), 95 % довірчий інтервал {low:.0%}-{high:.0%}")
