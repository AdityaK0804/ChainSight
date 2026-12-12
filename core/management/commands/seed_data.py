from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from core.sample import populate


class Command(BaseCommand):
    help = 'Populate a specific workspace, or a dedicated inactive sample account.'

    def add_arguments(self, parser):
        parser.add_argument('--username')

    def handle(self, *args, username, **kwargs):
        if username:
            try:
                owner = User.objects.get(username=username)
            except User.DoesNotExist:
                raise CommandError('Unknown username.')
        else:
            owner, _ = User.objects.get_or_create(username='sample', defaults={'is_active': False})
            if owner.is_active:
                raise CommandError('The sample username is taken. Specify --username explicitly.')
        self.stdout.write(f'{owner.username}: {populate(owner)}')
