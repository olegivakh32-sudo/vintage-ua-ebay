"""Server-only Supabase queue client. Limit every request to its configured owner."""
import json
import re

import requests

from p115_queue import QueueBlocked


class CloudQueue:
    rpc = 'queue_command'

    def __init__(self, project, key, *, owner='owner'):
        if not re.fullmatch('[a-z0-9]{20}', project) or not key:
            raise ValueError('Missing queue project or service binding.')
        self.owner = owner
        self.url = f'https://{project}.supabase.co/rest/v1/rpc/{self.rpc}'
        self.headers = {'apikey': key, 'Authorization': 'Bearer ' + key,
                        'Content-Profile': 'lotnexo_analysis'}

    def command(self, operation, **args):
        with requests.post(self.url, headers=self.headers, timeout=(4,15), allow_redirects=False,
                           json={'operation':operation, 'tenant':self.owner, 'args':args}) as response:
            if response.status_code != 200:
                raise RuntimeError(f'Queue service HTTP {response.status_code}')
            result = response.json()
        if isinstance(result, dict) and 'blocked' in result:
            raise QueueBlocked(result['blocked'])
        return result

    def check_owner(self, owner):
        if owner != self.owner:
            raise QueueBlocked('INVALID_SCOPE')

    def authorize(self, owner, *, lot, day, month):
        self.check_owner(owner)
        if any(type(v) is not int for v in (lot,day,month)) or not 0 < lot <= min(40000,day) or not day <= month <= 1_000_000_000:
            raise ValueError('Invalid limits.')
        self.command('authorize',lot=lot,day=day,month=month)

    def revoke(self, owner):
        self.check_owner(owner)
        self.command('revoke')

    def enabled(self, owner):
        self.check_owner(owner)
        return self.command('enabled') is True

    def enqueue(self, owner, case_id, seal, *, refresh_revision=None):
        self.check_owner(owner)
        return self.command('enqueue',case_id=case_id,seal=seal,refresh_revision=refresh_revision)

    def claim(self):
        return self.command('claim')

    def begin_paid(self, job, ceiling):
        self.check_owner(job['owner'])
        if type(ceiling) is not int or ceiling<=0:
            raise ValueError('Invalid cost.')
        receipt = self.command('begin_paid', id=job['id'], lease=job['lease'], ceiling=ceiling)
        if receipt != {'reservation': job['id'], 'ceiling': ceiling}:
            raise QueueBlocked('RESERVATION_UNVERIFIED')

    def finish(self, job, result, spent=None):
        self.check_owner(job['owner'])
        self.command('finish',id=job['id'],lease=job['lease'],
                     result=json.dumps(result,ensure_ascii=False),spent=spent)

    def reject(self, job):
        self.check_owner(job['owner'])
        self.command('reject',id=job['id'],lease=job['lease'])

    def lookup(self, owner, case_id, seal):
        self.check_owner(owner)
        return self.command('lookup',case_id=case_id,seal=seal)

    def ready_cases(self, owner):
        self.check_owner(owner)
        return self.command('ready_cases')

    def results(self, owner, case_id):
        self.check_owner(owner)
        return self.command('results',case_id=case_id)

    def imported(self, job):
        self.check_owner(job['owner'])
        self.command('imported',id=job['id'])



class StorageTraffic(CloudQueue):
    rpc = 'storage_traffic_command'

    def __init__(self, project, key, cap):
        super().__init__(project, key)
        if not 1 <= cap <= 5_000_000_000:
            raise ValueError('Invalid P115 Storage read budget.')
        self.cap = cap

    def command(self, operation, **args):
        return super().command(operation, cap=self.cap, **args)
