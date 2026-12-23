"""One turn's working copy. Only validated public results enter the checkpoint."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date
from functools import partial
from core import tracing
from core.objectives import Objective, Progress, progress, receipt
from providers.provider import refresh_fares
from tools.results import Catalog, Report, question, search_report, summarize

from agents.budget import compare
from agents.router import (FIELDS_BY_SECTION, PRICE_FIELDS, RESULT_KEYS, merge_trip, prepare, worker_node,
                           search_flights, search_hotels, search_activities)
from agents.schedule import coordinate_stays
from schemas.planner import FlightOption, SectionResult, Trip, TurnUpdate, SECTION_NAMES


def dump(value):
    return value.model_dump(mode="json") if value is not None else None


class TravelSession:
    def __init__(self, state, model, *, planner=False):
        self.planner = planner
        self.comparison_dates = list(state.get("comparison_dates") or [])
        # Only the structured planner carries a workflow across user messages.
        workflow = state if planner else {}
        self.trip = Trip.model_validate(state.get("trip") or {})
        self.intent = state.get("traveler_intent")
        self.explored = []
        self.alternative_cache = {}
        self.initially_empty = not state.get("trip") and not state.get("catalog") and not state.get("saved_results")
        self.today = date.fromisoformat(state["today"])
        self.scope = state.get("evidence_scope", "initial")
        self.reset = False
        self.services = list(workflow.get("last_requested", []))
        self.objective = Objective.model_validate(state["objective"]) if workflow.get("objective") else None
        self.prior_objective = self.objective
        self.active = False
        self.declared = False
        self.completion = None
        self.prior_progress = workflow.get("objective_progress")
        self.pending = list(workflow.get("pending", []))
        self.saved = {k: SectionResult.model_validate(v) for k, v in state.get("saved_results", {}).items()}
        self.raw = {k: SectionResult.model_validate(v) for k, v in state.get("discoveries", {}).items()}
        self.catalog = Catalog.model_validate(state.get("catalog") or {})
        self.reused = set()
        self.presented_comparison = None
        self.plan_inputs = None
        self.flight = FlightOption.model_validate(state["selected_flight"]) if state.get("selected_flight") else None
        self.hotel = state.get("locked_hotel")
        self.workers = {"flight": partial(search_flights, model=model), "hotel": search_hotels,
                        "activity": search_activities}
        self.allowances = {}
        self.revision = 0
        self.plan_changed = False
        self.cards = {}
        self.archive = []
        self.matrix = self.comparison = None
        self.errors = []
        self.edits = {}
        self.searched = {}
        self.airports = {}
        self.last_question = ""
        # Upgrade active results from older checkpoints, including the hidden flight pool.
        for name, group in self.saved.items():
            if group.dataset_id in self.catalog.sources or not group.options:
                continue
            seen = [o.id for o in group.options]
            if name == "flight":
                group.options.extend(FlightOption.model_validate(f) for f in state.get("flight_pool", [])
                                     if f["id"] not in seen)
            original = self.raw.get(name, group)
            if name == "flight":
                # Earlier versions embedded a stale display count in the source message.
                original = group.model_copy(update={"message": "Previously saved flight quotes."})
            work, _ = self.prepare([name])
            group.dataset_id = self.catalog.add(self.trip, original, self.criteria(name, work), seen)
            if name in self.raw:
                self.raw[name].dataset_id = group.dataset_id
        self.reused.update(self.catalog.sources)

    def inventory(self):
        return self.catalog.inventory(self.saved)

    def criteria(self, name, work):
        keys = FIELDS_BY_SECTION[name] - {"pace"}
        if name in ("flight", "hotel"):
            keys = keys | PRICE_FIELDS
        fields = {k: work["trip"].get(k) for k in keys}
        if name == "hotel":
            fields.update(check_in=work["check_in"], check_out=work["check_out"])
        if name == "activity":
            fields.update(start=work["activity_start"], duration=work["activity_days"])
        return fields

    def invalidate_plan(self):
        self.plan_changed = True
        self.matrix = self.comparison = self.presented_comparison = None
        if "activity" in self.cards and self.cards["activity"].days:
            self.cards.pop("activity")
        self.revision += 1

    def update(self, turn: TurnUpdate, clear=(), preview=False, release=False, scope=None, *, goal=None, excluded=None):
        if turn.new_trip and self.initially_empty and self.edits:
            # Preserve offsets just resolved in this same first request.
            turn = turn.model_copy(update={"new_trip": False})
        trip, changes, issues = merge_trip(self.trip, turn, clear)
        services = list(turn.sections or ([] if turn.new_trip else self.services))
        objective = None if turn.new_trip else self.objective
        if goal == "options" and not services:
            # A subsequent search can supply the service names in the same batch.
            goal = None
        if self.planner and self.declared and not preview:
            # Only a new user turn can replace an already declared objective.
            if turn.new_trip or (goal and goal != self.objective.goal):
                return question("Keep the current objective until the traveler changes it.")
            objective = self.objective
        elif scope is not None and (goal or (excluded is not None and objective)):
            kind = goal or objective.goal
            if kind == "itinerary" and goal and not turn.sections:
                services = ["activity"]
            if excluded is None:
                excluded = objective.excluded if objective and objective.goal == kind else []
            try:
                objective = Objective.define(kind, services, excluded, scope)
            except ValueError as error:
                if not preview:
                    self.active = True
                return question(str(error))
        if objective:
            services = objective.services.copy()
        affected = {k for k, keys in FIELDS_BY_SECTION.items() if (changes - {"pace"}) & keys}
        if "flight" in affected and (changes & FIELDS_BY_SECTION["flight"]) == {"days"} and (
                trip.trip_type == "one_way" or trip.return_date):
            affected.remove("flight")
        if not (release or turn.new_trip or preview):
            if (self.flight and "flight" in affected) or (self.hotel and "hotel" in affected):
                self.errors = ["Changing these details affects a selected option. Ask before releasing it."]
                return question(self.errors[0])
        work, questions = prepare(trip, services, self.today, "flight" in services, None if release or turn.new_trip else self.flight)
        if not services or ((not objective or objective.goal == "options") and not changes and not turn.new_trip
                            and all(name in self.saved and self.saved[name].options for name in services)):
            # Showing saved options doesn't require the details for a fresh search.
            # search() validates provider inputs independently before making a lookup.
            questions = []
        if not preview:
            if objective != self.objective:
                self.revision += 1
            self.objective = objective
            if self.planner:
                self.declared |= bool(objective and (goal or excluded is not None))
                self.active |= self.declared or bool(scope and turn.sections) or bool(changes and objective)
            elif scope is not None and (turn.sections or turn.new_trip):
                # An explicit service list applies only to this turn.
                self.declared = bool(turn.sections)
            if turn.new_trip or changes & {"origin", "destination", "departure_date", "departure_airport", "arrival_airport"}:
                self.comparison_dates = []
            if objective and objective.goal == "save_only":
                questions = []
            if turn.new_trip:
                self.intent = None
                self.explored.clear()
                self.alternative_cache.clear()
                self.saved.clear()
                self.raw.clear()
                self.cards.clear()
                self.archive.clear()
                self.catalog = Catalog()
                self.scope = scope
                self.reset = True
                self.edits.clear()
                self.searched.clear()
            if turn.new_trip or release:
                self.hotel = self.flight = None
            for name in affected:
                self.saved.pop(name, None)
                self.cards.pop(name, None)
                self.raw.pop(name, None)
            if affected:
                self.catalog.last_query = None
            if changes or turn.new_trip or release or services != self.services or issues != self.errors:
                self.invalidate_plan()
            self.trip, self.services, self.errors = trip, services, issues
            self.pending = list(services) if questions or issues else []
            self.last_question = " ".join(issues + questions)
        if objective and not preview and scope is not None:
            tracing.event(None, "Trip objective", "done", **objective.public())
        facts = dump(trip)
        return Report(status="needs_input" if issues or questions else "ok",
                      message=" ".join(issues + questions) or ("Preview only" if preview else "Trip updated"),
                      data={"changes": {k: facts[k] for k in sorted(changes)}, "services": services,
                            **({"objective": objective.goal} if objective else {}),
                            "return_on": work["return_on"], "check_in": work["check_in"], "check_out": work["check_out"]})

    def prepare(self, names):
        # Reuse the dates of an active stay derived from a previous combined search.
        prior_stay = self.saved.get("hotel")
        use_arrival = bool(self.flight or "flight" in self.services or "flight" in names or
                           ("hotel" in names and prior_stay and prior_stay.options and not self.trip.check_in_date))
        return prepare(self.trip, names, self.today, use_arrival, self.flight)

    def search(self, services, refresh=False, focus=None, *, turn_id=None):
        """Validate and resolve cache hits once, run providers concurrently, commit in request order."""
        names = services  # SearchTravel has already validated and deduplicated the list.
        if self.objective and self.objective.goal == "save_only":
            return question("This request is for saving details only. Do not search.")
        if self.planner:
            self.active = True
            if not self.objective:
                self.objective = Objective.define("options", names, [], turn_id)
            self.services = self.objective.services.copy()
        elif not self.declared:
            self.services = list(dict.fromkeys([*self.services, *names]))
        if not set(names).issubset(self.services):
            return question("These services were excluded from this request.")
        work, questions = self.prepare(self.services if self.planner or self.declared else names)
        if self.errors or questions:
            self.pending = list(dict.fromkeys([*self.pending, *names]))
            self.last_question = " ".join(self.errors + questions)
            return question(self.last_question)

        work.update(manual=False, dataset=True, flight_only=self.services == ["flight"])
        reports, jobs = {}, {}
        for name in names:
            criteria = self.criteria(name, work)
            if name == "activity" and focus:
                criteria["focus"] = focus
            if not refresh:
                saved = self._reuse(name, criteria)
                if saved is not None:
                    reports[name] = saved
                    continue
            if (name == "flight" and self.flight) or (name == "hotel" and self.hotel):
                reports[name] = question("An option is selected. Ask before releasing it for a new search.")
                continue
            inputs = dict(work)
            if name == "flight":
                inputs["airport_cache"] = self.airports
            if name == "activity":
                inputs["activity_focus"] = focus
            jobs[name] = (inputs, criteria)

        if len(jobs) > 1:
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                futures = {name: pool.submit(copy_context().run, self._lookup, name, inputs, refresh)
                           for name, (inputs, _) in jobs.items()}
                results = {name: future.result() for name, future in futures.items()}
        else:
            results = {name: self._lookup(name, inputs, refresh) for name, (inputs, _) in jobs.items()}

        for name, section in results.items():
            self.invalidate_plan()
            if section.status == "ok":
                self.catalog.add(self.trip, section, jobs[name][1])
                self.cards.pop(name, None)
            else:
                self.cards[name] = section
            if name != "flight":
                self.raw[name] = section
            self.saved[name] = section
            reports[name] = summarize(section)
        self.pending = [k for k in self.pending if k not in reports or reports[k].status == "needs_input"]
        return search_report({name: reports[name] for name in names})

    def _reuse(self, name, criteria):
        for key, dataset in reversed(list(self.catalog.sources.items())):
            if dataset.result.section != name:
                continue
            previous = dataset.criteria
            if name == "activity" and "focus" not in criteria:
                # An omitted focus may reuse the existing category for the same trip.
                previous = {k: v for k, v in previous.items() if k != "focus"}
            if previous != criteria:
                continue
            group = dataset.result.model_copy(deep=True)
            if getattr(self.saved.get(name), "dataset_id", None) != key:
                self.invalidate_plan()
                self.saved[name] = group
                if name != "flight":
                    self.raw[name] = group
            self.reused.add(key)
            tracing.event(None, SECTION_NAMES[name].title(), "reused", kind="cache", options=len(group.options))
            return summarize(group, message="Reused saved results. Use present_results to display.")
        return None

    def _lookup(self, name, work, refresh):
        key = (name, self.trip.model_dump_json(), work["check_in"], work["check_out"], work.get("activity_focus"), refresh)
        if key not in self.searched:
            token = refresh_fares.set(refresh)
            try:
                # Each service owns its own allowance and gets the caller's tracing context.
                result = worker_node({"work": work}, section=name, worker=self.workers[name],
                                     allowances=self.allowances, node=f"{tracing.parent.get()}-{name}")
                self.searched[key] = result[RESULT_KEYS[name]]
            except Exception:
                # Unexpected adapter errors must not discard other services' verified results.
                return SectionResult(section=name, status="error", retryable=True,
                                     message=f"The {SECTION_NAMES[name]} search could not finish.")
            finally:
                refresh_fares.reset(token)
        return SectionResult.model_validate(self.searched[key])

    def schedule(self, full=False, references=None):
        if not self.planner and full:
            if self.declared and set(self.services) != set(SECTION_NAMES):
                return question("A combined plan requires flights, hotels and activities.")
            self.services = list(SECTION_NAMES)
        if (self.active or (self.objective and self.objective.needs_days)) and full and set(self.services) != set(SECTION_NAMES):
            return question("A combined plan requires all three services in scope.")
        if self.objective and self.objective.needs_days:
            self.active = True
        references = references or {}
        selected = {}
        for name, key in references.items():
            refs = self.catalog.resolve(key, self.saved)
            active = self.saved.get(name)
            if not refs or not active or any(ref[0] != active.dataset_id for ref in refs):
                return question(f"Choose a {name} dataset or query matching the active trip.")
            options = [self.catalog.item(ref).model_copy(deep=True) for ref in refs]
            lock = self.flight.id if name == "flight" and self.flight else self.hotel if name == "hotel" else None
            if lock and not any(o.id == lock for o in options):
                return question("The dataset excludes a selected option. Ask before releasing it.")
            selected[name] = active.model_copy(update={"options": options})
        signature = {name: [o.id for o in group.options] for name, group in selected.items()}
        if self.plan_inputs != signature:
            self.matrix = self.comparison = None
            self.plan_inputs = signature
        allowed = set(self.services) if self.active else set(SECTION_NAMES)
        names = list(SECTION_NAMES) if full else [k for k in ("hotel", "activity") if k in self.raw and k in allowed]
        if not names:
            return question("Search for places or hotels first.")
        work, questions = self.prepare(names)
        if questions or self.errors:
            return question(" ".join(self.errors + questions))
        if self.matrix is None:
            results = {k: selected.get(k, v).model_copy(deep=True) for k, v in self.raw.items() if k in allowed}
            # Limit route-matrix work separately from searchable and displayable records.
            for name, cap in (("hotel", 10), ("activity", 30)):
                if name in results:
                    choices = results[name].options
                    if name == "hotel" and self.hotel:
                        choices.sort(key=lambda o: o.id != self.hotel)
                    results[name].options = choices[:cap]
            self.planning_places = list(results["activity"].options) if "activity" in results else []
            self.matrix = coordinate_stays(work, results.get("hotel"), results.get("activity"), self.hotel)
            self.saved.update(results)

        if full:
            if self.comparison is None:
                places = self.planning_places
                available = dict(self.saved)
                if "flight" in selected:
                    available["flight"] = selected["flight"]
                self.comparison = compare(self.trip, work, available, places, self.matrix,
                                          self.flight.id if self.flight else None, self.hotel)
            c = self.comparison
            return Report(status="ok" if c.plans else "empty", message=c.message, count=len(c.plans),
                          data=dict(checked=c.checked, plans=[
                              dict(label=p.label, flight=p.flight.title[:60], hotel=p.hotel.title[:60],
                                   currency=p.currency, low=p.low_minor / 100, high=p.high_minor / 100,
                                   unknowns=p.unknowns) for p in c.plans]))
        result = self.saved.get("activity") or self.saved["hotel"]
        report = summarize(result)
        report.data.update(days=len(result.days), travel_minutes=sum(d.travel_minutes for d in result.days),
                           base=result.base_name, visits=sum(len(d.visits) for d in result.days))
        return report

    def present_plan(self, key, count):
        if self.active and "activity" not in self.services:
            return question("The current objective excludes an itinerary.")
        if key == "plans":
            if self.comparison is None:
                return question("Compare plans before displaying them.")
            plans = self.comparison.plans
            if isinstance(count, int):
                plans = plans[:count]
            self.presented_comparison = self.comparison.model_copy(update={"plans": plans})
            return Report(count=len(plans), message="Plan comparison queued.")
        group = self.saved.get("activity")
        if not group or not group.days or self.matrix is None:
            return question("Build the itinerary before displaying it.")
        self.cards["activity"] = group
        return Report(count=len(group.days), message="Itinerary queued.")

    def interrupted(self, reason=None):
        reason = reason or "The assistant could not finish its summary."
        if self.planner and self.active and self.objective and self.objective.goal != "save_only":
            check = progress(self)
            self.completion = check.public()
            check.trace(self.objective)
            return self.finish(f"{receipt(self, check)} {reason}")
        lines = []
        for group in [*self.cards.values(), *self.archive]:
            if group.options:
                prefix = "saved " if group.historical else ""
                label = "option" if len(group.options) == 1 else "options"
                lines.append(f"Showing {len(group.options)} {prefix}{group.section} {label}.")
            elif group.message:
                lines.append(group.message)
        if self.presented_comparison:
            lines.append(self.presented_comparison.message)
        if not lines and not self.last_question:
            counts = [f"{len(self.saved[name].options)} {name}" for name in self.services
                      if name in self.saved and self.saved[name].options]
            if counts:
                lines.append("Saved results (" + ", ".join(counts) + "). Ask to see them without searching again.")
        if not lines:
            lines.append(self.last_question or "Your trip data is saved. Please try again in a moment.")
        return self.finish(" ".join([*lines, reason]))

    def _agent_status(self):
        """Report the work performed to the UI without rewriting the model's answer."""
        names = list(dict.fromkeys([*self.services, *self.cards]))
        if not names and not self.errors:
            return None
        check = Progress(needs_input=bool(self.errors or self.pending))
        plans = self.presented_comparison and self.presented_comparison.plans
        for name in names:
            group = self.saved.get(name)
            if group and group.status == "needs_input":
                check.needs_input = True
            elif group and group.status in ("error", "empty"):
                check.unavailable.append(name)
            elif group and group.options:
                check.evidence.append(name)
                card = self.cards.get(name)
                if plans or (card and card.options):
                    check.displayed.append(name)
                else:
                    check.missing.append(name + "_presentation")
            else:
                check.missing.append(name + "_evidence")
        if plans:
            check.itinerary_days = len(plans[0].days)
        elif "activity" in self.cards:
            check.itinerary_days = len(self.cards["activity"].days)
        return check.public()

    def finish(self, answer):
        if self.explored:
            shown = list(dict.fromkeys(s.section for s in self.explored if s.options))
            failed = [s.section for s in self.explored if not s.options]
            needs_input = any(s.status == "needs_input" for s in self.explored)
            self.completion = dict(status="needs_input" if needs_input else "partial" if failed else "complete", displayed=shown,
                                   evidence=shown, unavailable=list(dict.fromkeys(failed)),
                                   alternatives=len(self.explored), missing=[], needs_input=needs_input, itinerary_days=0)
            tracing.event(None, "Compare alternatives", "clarify" if needs_input else "done", kind="validation",
                          outcome=self.completion["status"], alternatives=len(self.explored), displayed=shown)
        elif not self.planner:
            self.completion = self._agent_status()
            if self.completion:
                tracing.event(None, "Search summary", "clarify" if self.completion["needs_input"] else "done",
                              kind="validation", outcome=self.completion["status"], displayed=self.completion["displayed"])
        if self.planner and self.active and self.completion is None:
            check = progress(self)
            self.completion = check.public()
            if not self.objective or self.objective.goal != "save_only":
                check.trace(self.objective)
                if check.status != "complete":
                    answer = f"{receipt(self, check)} {answer}"
        objective = self.objective
        if not self.explored and self.completion and self.completion["status"] == "complete":
            self.pending = []
        saved_progress = self.completion if self.active and not self.explored else self.prior_progress
        if objective and objective.goal == "save_only":
            objective = None if self.reset else self.prior_objective
            saved_progress = None if self.plan_changed else self.prior_progress
        return {**dict.fromkeys(RESULT_KEYS.values()), "work": {}, "sections": [], "more_results": None,
                  "retry_requested": False, "reply": answer, "traveler_intent": self.intent, "agent_cards": [
                    dump(self.cards[k]) for k in SECTION_NAMES if k in self.cards] + [dump(s) for s in self.archive],
                "selected_comparison": dump(self.presented_comparison), "trip": dump(self.trip),
                "last_requested": self.services or list(self.cards), "pending": self.pending if self.planner else [],
                "comparison_dates": self.comparison_dates, "evidence_scope": self.scope,
                "objective": dump(objective), "completion": self.completion,
                "objective_progress": saved_progress if objective else None,
                "saved_results": {k: dump(v) for k, v in self.saved.items()},
                "discoveries": {k: dump(v) for k, v in self.raw.items()}, "flight_pool": [],
                "catalog": dump(self.catalog),
                "selected_flight": dump(self.flight), "selected_flight_id": self.flight.id if self.flight else None,
                "locked_hotel": self.hotel, **({"comparison_turn": None, "last_comparison": None} if self.plan_changed else {})}
