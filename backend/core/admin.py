from django.contrib import admin

from .models import Card, Device, RegistrationSession, Student, Transaction, Wallet

admin.site.register(Student)
admin.site.register(Card)
admin.site.register(Wallet)
admin.site.register(Device)
admin.site.register(RegistrationSession)
admin.site.register(Transaction)
