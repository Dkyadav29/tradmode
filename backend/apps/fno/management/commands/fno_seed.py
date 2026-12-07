from django.core.management.base import BaseCommand

from apps.fno import contracts, phases
from apps.fno.models import DeploymentState, FnoConfig


class Command(BaseCommand):
    help = "Seed the live F&O layer: index lot-size revisions (NSE FAOP70616), deployment phase gates, default config and global kill switch."

    def handle(self, *args, **opts):
        n = contracts.seed_lot_revisions()
        phases.ensure_gates()
        cfg = FnoConfig.get()
        state = DeploymentState.get()
        from apps.fno import killswitch

        killswitch.switch_for(None)
        self.stdout.write(f"lot revisions created: {n}; phase gates ensured; config id {cfg.pk}; deployment phase {state.phase}; global kill switch armed")
