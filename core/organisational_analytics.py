"""Manager aggregates. Appointment evidence is distinct from payment."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from .models import Appointment, AppointmentFeedEvent, ContactResult, Route, RouteStep, ServicePrice, Workspace


DEMO_PRICES = {
    "Консультация по результатам": Decimal("1800"),
    "Дополнительное исследование": Decimal("2400"),
    "Повторный приём": Decimal("1500"),
    "Контрольное исследование": Decimal("3200"),
}


def _history(workspace):
    from .appointment_sync import _step_for_event

    history = defaultdict(list)
    for row in Appointment.objects.filter(workspace=workspace).select_related("slot"):
        uid = ("local", row.pk)
        history[row.step_id].append((row.created_at, uid, "scheduled", row.slot.starts_at))
        if row.status == Appointment.Status.COMPLETED:
            history[row.step_id].append((row.updated_at, uid, "attended", row.slot.starts_at))
        elif row.status in {"cancelled", "missed"}:
            # An ordinary transfer does not constitute a lost visit.
            state = "transferred" if row.reason == "Организационный перенос записи" else row.status
            history[row.step_id].append((row.updated_at, uid, state, None))

    feed = AppointmentFeedEvent.objects.filter(workspace=workspace).order_by("observed_at", "pk").select_related("step__route__study", "service")
    for event in feed:
        if event.step_id:
            candidates = [event.step.route]
        elif event.assignment_uid:
            candidates = Route.objects.filter(workspace=workspace, patient_id=event.patient_id,
                steps__service_id=event.service_id).select_related("study").distinct()
        else:
            continue
        matched = []
        for route in candidates:
            step_id = _step_for_event(workspace, route, event)
            if isinstance(step_id, int):
                matched.append(step_id)
        if len(set(matched)) != 1:
            continue
        history[matched[0]].append((event.observed_at, (event.source, event.appointment_uid),
                                    event.state, event.starts_at))
    return history


def _journey(events):
    # One required service step is counted once even across sources and reschedules.
    lost = booked = attended = None
    interrupted = set()
    active = set()
    returns = set()
    starts = {}
    visits = {}
    for at, uid, state, start in sorted(events, key=lambda row: row[0]):
        if start:
            starts[uid] = start
        if state in {"missed", "cancelled", "transferred", "unknown"}:
            active.discard(uid)
            visits.pop(uid, None)
            if state in {"missed", "cancelled"}:
                lost = lost or at
                interrupted.add(uid)
                returns.discard(uid)
            continue
        if state == "rescheduled":
            interrupted.discard(uid)
        if state not in {"scheduled", "rescheduled", "attended"}:
            continue
        if (uid not in active and lost and at > lost and uid not in interrupted
                and (state != "attended" or not start or start > lost)):
            returns.add(uid)
            # A feed may report an already attended visit without a booking event.
            booked = booked or (min(start, at) if state == "attended" and start else at)
        active.add(uid)
        if state == "attended" and uid in returns:
            visit = starts.get(uid, at)
            if visit >= booked and visit <= timezone.now():
                visits.setdefault(uid, visit)
    if visits:
        attended = min(visits.values())
    return lost, booked, attended, bool(lost and not active)


def _financial_metrics(workspace, steps, contacts, days):
    demo = workspace.kind == Workspace.Kind.DEMO
    prices = defaultdict(list)
    if not demo:
        for price in ServicePrice.objects.filter(service__workspace=workspace).order_by("-valid_from"):
            prices[price.service_id].append(price)

    def cost(step, day):
        if demo:
            return DEMO_PRICES.get(step.service.name)
        return next((p.amount for p in prices[step.service_id] if p.valid_from <= day), None)

    # Real operation timestamps, including those in a simulated workspace.
    end = timezone.localdate()
    start = end - timedelta(days=days - 1) if days else None

    def inside(moment):
        return moment and timezone.localdate(moment) <= end and (not start or start <= timezone.localdate(moment))

    reached = defaultdict(list)
    for contact in contacts:
        if contact.outcome in {ContactResult.Outcome.REACHED, ContactResult.Outcome.SLOT_AGREED,
                               ContactResult.Outcome.CALLBACK, ContactResult.Outcome.NO_SUITABLE_TIME,
                               ContactResult.Outcome.RESCHEDULE_REQUESTED, ContactResult.Outcome.ALREADY_BOOKED,
                               ContactResult.Outcome.REFUSED_VISIT, ContactResult.Outcome.NEEDS_DOCTOR,
                               ContactResult.Outcome.EXAMINED_ELSEWHERE}:
            reached[contact.route_id].append(contact.created_at)

    history = _history(workspace)
    risk = visits = Decimal("0.00")
    missing_risk = missing_visits = visit_count = risk_count = 0
    restored = set()
    funnel = dict(detected=0, contacted=0, booked=0, attended=0)
    trend = defaultdict(lambda: {"detected": 0, "booked": 0, "attended": 0,
                                 "value": Decimal("0.00"), "unpriced": 0})

    def bucket(moment):
        day = timezone.localdate(moment)
        return trend[day.isoformat() if days and days <= 30 else day.strftime("%Y-%m")]

    for step in steps:
        lost, booked, attended, unresolved = _journey(history[step.pk])
        if unresolved and step.required and step.status not in {"completed", "cancelled"} and step.route.status == "active":
            amount = cost(step, workspace.working_date)
            risk_count += 1
            missing_risk += amount is None
            if amount is not None:
                risk += amount
        if inside(booked):
            restored.add(step.pk)
            bucket(booked)["booked"] += 1
        if inside(attended):
            amount = cost(step, timezone.localdate(attended))
            visit_count += 1
            missing_visits += amount is None
            row = bucket(attended)
            row["attended"] += 1
            if amount is None:
                row["unpriced"] += 1
            else:
                visits += amount
                row["value"] += amount
        if inside(lost):
            bucket(lost)["detected"] += 1
            funnel["detected"] += 1
            # Contact evidence belongs to the route. Require the correct order.
            if any(lost < at and inside(at) and (not booked or at <= booked) for at in reached[step.route_id]):
                funnel["contacted"] += 1
                if inside(booked):
                    funnel["booked"] += 1
                    if inside(attended) and attended >= booked:
                        funnel["attended"] += 1

    return restored, {
        "synthetic": demo, "days": days, "through": end.isoformat(),
        "at_risk": str(risk), "risk_count": risk_count, "unpriced_risk": missing_risk,
        "attended": visit_count, "visit_value": str(visits), "unpriced_visits": missing_visits,
        "funnel": funnel, "trend": [{"period": key, **row, "value": str(row["value"])}
                                    for key, row in sorted(trend.items())],
    }


def organisational_snapshot(workspace, *, days=None):
    today = workspace.working_date
    routes = list(Route.objects.filter(workspace=workspace).only("id", "status", "attention_reason"))
    live_ids = [route.id for route in routes if route.status in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    incomplete_ids = set(RouteStep.objects.filter(
        workspace=workspace, route_id__in=live_ids, required=True,
    ).exclude(status=RouteStep.Status.COMPLETED).values_list("route_id", flat=True))
    overdue_ids = set(RouteStep.objects.filter(
        workspace=workspace, route_id__in=live_ids, required=True, due_date__lt=today,
    ).exclude(status=RouteStep.Status.COMPLETED).values_list("route_id", flat=True))
    reasons = Counter(route.attention_reason for route in routes if route.id in live_ids and route.attention_reason)
    contacts = ContactResult.objects.filter(workspace=workspace).only("route_id", "outcome", "created_at")
    if days:
        contacts = contacts.filter(created_at__date__range=(timezone.localdate() - timedelta(days=days-1), timezone.localdate()))
    outcomes = Counter(row.outcome for row in contacts)
    steps = RouteStep.objects.filter(workspace=workspace, route__workspace=workspace,
                                     service__workspace=workspace).select_related("route", "service")
    recovered_step_ids, finance = _financial_metrics(workspace, steps, contacts, days)
    completed_route_ids = {route.id for route in routes if route.status == Route.Status.COMPLETED}
    recovered_route_ids = set(RouteStep.objects.filter(
        workspace=workspace, route_id__in=completed_route_ids, id__in=recovered_step_ids,
    ).values_list("route_id", flat=True))
    return {
        "finance": finance,
        "as_of": today.isoformat(),
        "unfinished_routes": len(incomplete_ids),
        "overdue_routes": len(overdue_ids),
        "attention_reasons": dict(sorted(reasons.items())),
        "contact_outcomes": dict(sorted(outcomes.items())),
        "restored_appointments": len(recovered_step_ids),
        "restored_routes": len(recovered_route_ids),
        "definitions": {
            "unfinished_routes": "Активные или черновые маршруты с обязательным незавершённым этапом.",
            "overdue_routes": "Такие маршруты с обязательным незавершённым этапом, срок которого прошёл.",
            "attention_reasons": "Коды текущей организационной причины внимания у активных и черновых маршрутов.",
            "contact_outcomes": "Количество сохранённых исходов организационных контактов за выбранный период.",
            "restored_appointments": "Этапы с отменённой или пропущенной записью и последующей запланированной или состоявшейся записью.",
            "restored_routes": "Завершённые к текущему моменту маршруты с записью, восстановленной за период.",
        },
    }
