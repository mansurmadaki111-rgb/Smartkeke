import secrets

from django.core.management.base import BaseCommand, CommandError

from core.models import Device


class Command(BaseCommand):
    help = "Create a terminal (device) and print its secret key ONCE. Example: seed_device SK-001"

    def add_arguments(self, parser):
        parser.add_argument("device_id")
        parser.add_argument("--operator", default="", help="Operator name (optional)")
        parser.add_argument("--reset-key", action="store_true", help="Generate a new key for an existing device")

    def handle(self, *args, **opts):
        device_id = opts["device_id"].strip()
        existing = Device.objects.filter(device_id=device_id).first()
        if existing and not opts["reset_key"]:
            raise CommandError(f"{device_id} already exists. Use --reset-key to issue a new key.")

        key = secrets.token_urlsafe(24)
        device = existing or Device(device_id=device_id)
        device.set_key(key)
        if opts["operator"]:
            device.operator_name = opts["operator"]
        device.status = Device.Status.ACTIVE
        device.save()

        self.stdout.write(self.style.SUCCESS(f"Device {device_id} ready."))
        self.stdout.write("Put these in the ESP8266 config.h (the key is shown only once):")
        self.stdout.write(f'  #define DEVICE_ID   "{device_id}"')
        self.stdout.write(f'  #define DEVICE_KEY  "{key}"')
