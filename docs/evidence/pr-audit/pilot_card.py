"""Display one participant's current review card from the published pilot."""

import argparse
from pathlib import Path


def card(materials: str, participant: int, step: int) -> str:
    intro, _, table = materials.partition("## 给主持人的材料")
    choices = [line for line in intro.splitlines() if line.startswith("- ")]
    rows = [
        line
        for line in table.splitlines()
        if line.startswith(("| 1 |", "| 2 |", "| 3 |", "| 4 |"))
    ]
    if len(choices) != 4 or len(rows) != 4:
        raise ValueError("Check the pilot format before showing a card")
    question = step if participant % 2 else 5 - step
    number, common, extra = [
        cell.strip() for cell in rows[question - 1].strip("|").split("|")
    ]
    if number != str(question) or not common or not extra:
        raise ValueError("Check the assigned question before showing a card")
    with_summary = question in ((2, 3) if participant % 2 else (1, 4))
    lines = [common, extra] if with_summary else [common]
    return "\n".join([*lines, "", *choices])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("participant", type=int, choices=range(1, 4))
    parser.add_argument("step", type=int, choices=range(1, 5))
    args = parser.parse_args()
    source = Path(__file__).with_name("pilot.md").read_text(encoding="utf-8")
    print(card(source, args.participant, args.step))
