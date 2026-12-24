from django.urls import path

from . import api, views

urlpatterns = [
    # --- device endpoints (ESP8266) ---
    path("api/device/scan/", api.ScanView.as_view()),
    path("api/device/pay/", api.PayView.as_view()),
    path("api/device/activate/", api.ActivateView.as_view()),
    # --- staff JSON endpoints ---
    path("api/students/", api.StudentListCreate.as_view()),
    path("api/students/<int:pk>/", api.StudentDetail.as_view()),
    path("api/students/<int:pk>/registration-status/", api.RegistrationStatus.as_view()),
    path("api/students/<int:pk>/fund/", api.FundView.as_view()),
    path("api/transactions/", api.TransactionList.as_view()),
    path("api/devices/", api.DeviceListCreate.as_view()),
    path("api/devices/<int:pk>/pairing-code/", api.DevicePairingCode.as_view()),
    # --- staff website ---
    path("", views.home, name="home"),
    path("students/", views.students, name="students"),
    path("students/new/", views.student_new, name="student_new"),
    path("students/<int:pk>/register/", views.student_register, name="student_register"),
    path("students/<int:pk>/fund/", views.student_fund, name="student_fund"),
    path("students/<int:pk>/toggle-card/", views.student_toggle_card, name="student_toggle_card"),
    path("transactions/", views.transactions, name="transactions"),
    path("devices/", views.devices, name="devices"),
    path("devices/new/", views.device_new, name="device_new"),
    path("devices/<int:pk>/pair/", views.device_pair, name="device_pair"),
    path("devices/<int:pk>/toggle/", views.device_toggle, name="device_toggle"),
]
