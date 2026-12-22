import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from api import scan_job, scan_service


class Command(BaseCommand):
    help = ('Run the background scan job until stopped. Run exactly one, '
            'because a second one would submit and collect every scan twice.')

    def handle(self, *args, **options):
        scan_service.failInterruptedJobs()
        print(f'[scan_job] running, one tick every {settings.SCAN_JOB_SECONDS} seconds')
        while True:
            time.sleep(settings.SCAN_JOB_SECONDS)
            # MySQL drops idle connections, and this process outlives any one of them.
            close_old_connections()
            scan_job.runScanJob()
