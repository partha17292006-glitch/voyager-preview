"""Local rules for exact calendar offsets and paging a previous flight search."""
import re
from agents.date_resolver import resolve_dates


def apply_dates(turn, state, prompt):
    if re.search(r"\b(cheapest|most affordable|lowest fare)\b", prompt, re.I):
        turn.changes.lowest_fare = True
    resolve_dates(turn, state, prompt)


def flight_followup(state, saved, trip):
    flight = saved.get("flight")
    if not flight or not flight.get("options") or not trip.departure_date:
        return None
    prompt = state["messages"][-1].content.casefold().strip(" .?!")
    pool = state.get("flight_pool", [])
    if re.fullmatch(r"(?:only |just )(?:one|1)(?: flights?| options?)?", prompt):
        count = len(flight["options"]) + len(pool)
        if count == 1:
            return {"reply": f"Only one matching itinerary came back for {trip.departure_date:%d %b %Y}. "
                    "Other flights may exist. Try another date or a nearby airport."}
        return {"reply": f"The search found {count} matches. Ask for more options to see any remaining fares."}
    if not re.fullmatch(r"(?:(?:show me |show |any |give me )?(?:more|other|another)(?: (?:options?|flights?|alternatives?))?|alternatives?)", prompt):
        return None
    if not pool:
        return {"reply": f"No additional flights remain in the saved search for {trip.departure_date:%d %b %Y}. "
                "Try a different date or airport, or ask me to search again."}
    extra = {**flight, "additional_page": True, "options": pool[:3], "message": "Additional options from the previous search."}
    saved["flight"] = {**flight, "options": flight["options"] + pool[:3]}
    return {"flight_pool": pool[3:], "more_results": extra, "saved_results": saved,
            "reply": f"Here are {len(pool[:3])} more flight options for {trip.departure_date:%d %b %Y}."}
