"""Resumable HTTPS acceptance for the dedicated free P115 Render service."""
import argparse
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import monotonic, sleep
from uuid import uuid4

import requests


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def save(path, value):
    temporary = path.with_suffix('.pending')
    temporary.write_text(json.dumps(value, indent=2))
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('origin')
    parser.add_argument('revision')
    parser.add_argument('checkpoint', type=Path)
    parser.add_argument('photos', type=Path, nargs='*')
    parser.add_argument('--after-restart', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    require(re.fullmatch(r'https://lotnexo-p115-acceptance(?:-[a-z0-9]+)?\.onrender\.com', args.origin),
            'Expected the dedicated P115 hostname')
    require(re.fullmatch('[0-9a-f]{40}',args.revision), 'Expected full revision')
    session = requests.Session()

    def call(method, path, expected=200, **options):
        reply = session.request(method, args.origin+path, allow_redirects=False, timeout=(5,75), **options)
        require(reply.status_code==expected, f'{method} {path} returned HTTP {reply.status_code}')
        return reply

    call('GET','/',401)
    login = call('GET', '/login')
    nonce = re.search(r'name="login_token" value="([A-Za-z0-9_-]{43}\.[a-f0-9]{64})"', login.text)
    require(nonce, 'Login CSRF token missing')
    session.headers['Origin'] = args.origin
    call('POST', '/login', 303, data={
        'login_token': nonce[1],
        'password': os.environ.get('LOTNEXO_TEST_PASSWORD') or getpass('Пароль тестового власника: '),
    })
    home = call('GET', '/')
    csrf = re.search(r'name="csrf-token" content="([A-Za-z0-9_-]{43})"', home.text)
    require(csrf, 'Owner CSRF token missing')
    session.headers['X-CSRF-Token'] = csrf[1]
    info = call('GET','/diagnostics/p115-acceptance').json()
    require(info['revision']==args.revision and info['profile']=='P115_FREE_ACCEPTANCE'
            and info['paid'] is False and info['authorization_enabled'] is False, 'Acceptance isolation mismatch')
    state = json.loads(args.checkpoint.read_text()) if args.checkpoint.is_file() else {
        'id':uuid4().hex,'revision':args.revision,'origin':args.origin,'instance':info['instance']}
    require(state['revision']==args.revision and state['origin']==args.origin, 'Checkpoint scope mismatch')
    if args.after_restart:
        require(state.get('hold_sha256') and state.get('instance') and info['instance']
                and info['instance']!=state['instance'], 'New Render instance not confirmed')
    else:
        require(1<=len(args.photos)<=24,'Supply 1–24 authorized photos')
        require(all(0 < path.stat().st_size <= 10*1024*1024 for path in args.photos), 'Invalid photo size')
        pictures = [path.read_bytes() for path in args.photos]
        hashes = [sha256(data).hexdigest() for data in pictures]
        require(not state.get('photos') or state['photos']==hashes,'Original photos changed')
        state['photos']=hashes
        save(args.checkpoint,state)
        upload='/uploads/'+state['id']
        phase=call('POST',upload+'/begin',json={'files':[{'sha256':hashes[i],'size':len(data)}
                                                         for i,data in enumerate(pictures)]}).json()
        if not phase.get('location'):
            chunk=2*1024*1024
            for index,data in enumerate(pictures):
                for offset in range(0,len(data),chunk):
                    if offset//chunk in phase['parts'][index]:
                        continue
                    part=data[offset:offset+chunk]
                    call('POST',f'{upload}/{index}/{offset//chunk}',data=part,
                         headers={'X-Part-SHA256':sha256(part).hexdigest()})
            call('POST',upload+'/finish',json={'main_photo':1})
    path='/case/'+state['id']
    for _ in range(2):
        call('POST',path+'/analyse-card',303)
    until=monotonic()+240
    while monotonic()<until:
        call('GET',path)
        snapshot=call('GET',path+'/card.json').json()
        if (snapshot.get('commercial') or {}).get('p115_analysis'):
            break
        sleep(3)
    else:
        raise RuntimeError('Result did not reach the commercial card')
    case,card=snapshot['case'],snapshot['commercial']
    require(case['photo_sha256']==state['photos'], 'Original photo digest mismatch')
    require(case['photo_order']==list(range(1,len(state['photos'])+1)) and case['main_photo']==1,
            'HOLD order or cover mismatch')
    require(card['p115_analysis']['status']=='FREE_COMPLETE' and card['cost_usd']=='0', 'Unexpected analysis mode')
    require(not state.get('analysis_job') or card['p115_analysis']['job']==state['analysis_job'], 'Duplicate analysis')
    hold=sha256(call('GET',path+'/originals.zip').content).hexdigest()
    require(hold==case['archive_sha256'] and (not state.get('hold_sha256') or state['hold_sha256']==hold),
            'HOLD archive changed')
    state.update(hold_sha256=hold,analysis_job=card['p115_analysis']['job'])
    save(args.checkpoint,state)
    print('Verified isolated HTTPS card:',args.origin+path)


if __name__=='__main__':
    main()
