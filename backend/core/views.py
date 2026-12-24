"""Staff website pages (server-rendered)."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import services
from .api import student_dict
from .models import Device, Student, Transaction
from .services import ServiceError

MESSAGES = {
    "invalid_input": "Please enter a name and a student ID.",
    "duplicate_student_id": "That student ID already exists.",
    "invalid_amount": "Enter a whole number greater than 0 (within the limit).",
    "student_not_active": "Student has no registered card yet.",
    "student_not_pending": "This student already has a card.",
    "no_card": "This student has no card.",
}


def _error(request, err):
    messages.error(request, MESSAGES.get(err.code, err.code))


@login_required
def home(request):
    return redirect("students")


@login_required
def students(request):
    rows = [student_dict(s) for s in Student.objects.select_related("card", "wallet").order_by("-created_at")]
    return render(request, "students.html", {"rows": rows})


@login_required
def student_new(request):
    if request.method == "POST":
        try:
            student, _ = services.create_student_with_session(
                request.POST.get("full_name"), request.POST.get("student_id")
            )
        except ServiceError as err:
            _error(request, err)
        else:
            return redirect("student_register", pk=student.pk)
    return render(request, "student_new.html")


@login_required
def student_register(request, pk):
    student = get_object_or_404(Student, pk=pk)
    if request.method == "POST":
        try:
            services.open_registration_session(student)
        except ServiceError as err:
            _error(request, err)
        return redirect("student_register", pk=pk)
    state = services.registration_status(student)
    return render(
        request,
        "register.html",
        {"student": student_dict(student), "state": state},
    )


@login_required
@require_POST
def student_fund(request, pk):
    student = get_object_or_404(Student, pk=pk)
    raw = (request.POST.get("amount") or "").strip()
    try:
        amount = int(raw)
    except ValueError:
        amount = None
    try:
        balance = services.fund_student(student, amount)
        messages.success(request, f"Funded {student.full_name}. New balance: NGN {balance}")
    except ServiceError as err:
        _error(request, err)
    return redirect("students")


@login_required
@require_POST
def student_toggle_card(request, pk):
    student = get_object_or_404(Student, pk=pk)
    try:
        new_status = services.toggle_card(student)
        messages.success(request, f"Card for {student.full_name} is now {new_status}.")
    except ServiceError as err:
        _error(request, err)
    return redirect("students")


@login_required
def transactions(request):
    qs = Transaction.objects.select_related("student", "device")
    selected = request.GET.get("student", "")
    if selected.isdigit():
        qs = qs.filter(student_id=int(selected))
    return render(
        request,
        "transactions.html",
        {
            "transactions": qs[:200],
            "students": Student.objects.order_by("full_name"),
            "selected": selected,
        },
    )


# ------------------------------------------------------------------ devices
def _pairing_page(request, device, code):
    return render(
        request,
        "pairing.html",
        {"device": device, "code": services.format_code(code), "minutes": settings.PAIRING_CODE_MINUTES},
    )


@login_required
def devices(request):
    return render(request, "devices.html", {"devices": Device.objects.order_by("device_id")})


@login_required
def device_new(request):
    if request.method == "POST":
        device, code = services.create_device(request.POST.get("operator_name", ""))
        return _pairing_page(request, device, code)   # shown once, never stored in plain text
    return render(request, "device_new.html")


@login_required
@require_POST
def device_pair(request, pk):
    device = get_object_or_404(Device, pk=pk)
    return _pairing_page(request, device, services.issue_pairing_code(device))


@login_required
@require_POST
def device_toggle(request, pk):
    device = get_object_or_404(Device, pk=pk)
    try:
        new_status = services.toggle_device(device)
        messages.success(request, f"{device.device_id} is now {new_status}.")
    except ServiceError:
        messages.error(request, "This device is not paired yet.")
    return redirect("devices")
