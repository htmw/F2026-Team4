
import csv
import argparse
import json
from pathlib import Path
from statistics import mean
from collections import Counter


def analyze_feedback(csv_path):
    with open(csv_path, encoding="utf-8-sig", newline="") as file:
        responses = list(csv.DictReader(file))

    if not responses:
        raise ValueError("No survey responses found.")

    columns = list(responses[0].keys())

    def average_rating(prefix):
        values = []

        for row in responses:
            for column in columns:
                if column.startswith(prefix):
                    value = row[column].strip()

                    if value:
                        rating = float(value)

                        if not 1 <= rating <= 5:
                            raise ValueError("Rating outside 1-5 scale.")

                        values.append(rating)

        return round(mean(values), 2) if values else None

    def percentage(prefix, answer):
        values = [
            row[column].strip()
            for row in responses
            for column in columns
            if column.startswith(prefix)
            and row[column].strip()
        ]

        if not values:
            return None

        return round(
            100 * sum(value == answer for value in values)
            / len(values),
            2,
        )

    participants = {
        row["Anonymous Participant ID"].strip()
        for row in responses
        if row["Anonymous Participant ID"].strip()
    }

    destinations = Counter(
        row["Destination city"].strip()
        for row in responses
    )

    overall_questions = [
        column for column in columns
        if column.startswith(
            "Rate the recommendations on each criterion"
        )
    ]

    overall_ratings = {
        column.split("[", 1)[1].rstrip("]"):
        average_rating(column)
        for column in overall_questions
    }

    attraction_count = sum(
        1
        for row in responses
        for column in columns
        if column.startswith("Attraction #")
        and row[column].strip()
    )

    results = {
        "total_responses": len(responses),
        "distinct_participant_ids": len(participants),
        "countries_evaluated": len({
            row["Destination country"].strip()
            for row in responses
        }),
        "destinations": dict(destinations),
        "attractions_evaluated": attraction_count,
        "overall_ratings_out_of_5": overall_ratings,
        "attraction_ratings_out_of_5": {
            "interest_match": average_rating(
                "A. Matches my personal interests"
            ),
            "budget_suitability": average_rating(
                "B. Fits my budget"
            ),
            "recommendation_quality": average_rating(
                "C. Overall quality of this recommendation"
            ),
        },
        "participant_feedback_percent": {
            "new_attractions": percentage(
                "D. Familiarity", "New to me"
            ),
            "definitely_include": percentage(
                "F. Would you include it", "Definitely"
            ),
            "position_about_right": percentage(
                "G. Was its rank position", "About right"
            ),
            "definitely_use_wanderwise": percentage(
                "Would you use WanderWise", "Definitely"
            ),
        },
    }

    return results


def main():
    parser = argparse.ArgumentParser(
        description="Analyze genuine WanderWise traveler feedback."
    )

    parser.add_argument(
        "--input",
        default="data/human_evaluation/responses.csv",
    )

    parser.add_argument(
        "--output",
        default="data/human_evaluation/results.json",
    )

    args = parser.parse_args()

    results = analyze_feedback(Path(args.input))

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)

    output.write_text(
        json.dumps(results, indent=4),
        encoding="utf-8",
    )

    print("\nWANDERWISE HUMAN EVALUATION")
    print("=" * 50)
    print(json.dumps(results, indent=4))
    print(f"\nResults saved to: {output}")


if __name__ == "__main__":
    main()
