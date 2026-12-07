from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.fno import killswitch
from apps.fno.models import AlgoRegistration


class Command(BaseCommand):
    help = "Execute and log the kill-switch drill (BRD §1.3): trigger, cancel pending orders for the Algo ID, prove a post-trigger order attempt is rejected, record the operator."

    def add_arguments(self, parser):
        parser.add_argument("--registration", help="AlgoRegistration id or Algo ID (omit for the global switch)")
        parser.add_argument("--operator", required=True, help="Email of the human operator triggering the drill")
        parser.add_argument("--keep-triggered", action="store_true", help="Leave the switch triggered after the drill")

    def handle(self, *args, **opts):
        user = get_user_model().objects.filter(email=opts["operator"].lower()).first()
        if user is None:
            raise CommandError(f"No user {opts['operator']}")
        reg = None
        if opts.get("registration"):
            key = opts["registration"]
            reg = AlgoRegistration.objects.filter(pk=key).first() if key.isdigit() else AlgoRegistration.objects.filter(algo_id=key).first()
            if reg is None:
                raise CommandError(f"No registration {key}")
        d = killswitch.run_drill(registration=reg, operator=user, reset_after=not opts["keep_triggered"])
        self.stdout.write(f"drill #{d.pk} {'PASSED' if d.passed else 'FAILED'}: triggered {d.triggered_at:%Y-%m-%d %H:%M:%S}, operator {d.operator_email}, "
                          f"pending before {d.pending_before}, cancelled {d.pending_cancelled}, post-trigger attempt rejected={d.post_trigger_attempt_rejected} ({d.rejection_code}), broker session={d.broker_session}")
