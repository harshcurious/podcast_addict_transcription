#!/usr/bin/env python3
"""Conservative archive-only cleanup. Default is dry-run; --delete enables removal.

An archived audio file is deleted only when it is at least a week old and every artifact
of its Episode checks out: the postprocess and Hindsight Receipts, the transcript files,
the completed Hindsight operation, and the stored document, byte for byte. Audio of an
earlier download of an Episode, whose transcript a later download took over, is deleted
once the later one passes all of that and the earlier Hindsight document is gone.

Root, bank, Hindsight URL, document text and Receipt names come from hindsight_save, so
the check cannot drift from what the pipeline writes. Run weekly by
podcast-audio-cleanup.timer (see systemd/). Holds logs/audio-cleanup.lock while it runs;
Intake.finish waits for it before archiving.
"""
import argparse, datetime, fcntl, hashlib, json, os, pathlib, re, stat, sys, time, urllib.error, urllib.parse, urllib.request

import hindsight_save

ROOT = hindsight_save.ROOT
BANK = hindsight_save.BANK_ID
API = f'{hindsight_save.API_URL}/v1/default/banks/{BANK}/'
AGE = 7 * 86400
PREFIX = hindsight_save.PROVENANCE

def digest(data): return hashlib.sha256(data).hexdigest()
def read_json(path): return json.loads(path.read_text(encoding='utf-8'))
def get(path):
    with urllib.request.urlopen(API + path, timeout=20) as r:
        return json.load(r)
def absent(path):
    try: get(path)
    except urllib.error.HTTPError as e:
        if e.code == 404: return True
        raise
    return False
def check_path(path, root):
    p = pathlib.Path(path)
    if not p.is_absolute() or p.is_symlink() or not p.resolve().is_relative_to(root.resolve()): raise ValueError('unsafe artifact path')
    if not p.is_file(): raise ValueError('missing artifact')
    return p

def verify(root, sha):
    docid = 'podcast:' + sha
    receipt_name = hindsight_save.pending_name(docid)
    if (root/'postprocess-pending'/f'{sha}.json').exists() or (root/'hindsight-pending'/receipt_name).exists(): raise ValueError('pending work')
    post = read_json(root/'postprocess-receipts'/f'{sha}.json')
    if post.get('skipped'): raise ValueError('not retained: ' + str(post['skipped']))
    if post.get('audio_sha256') != sha or post.get('hindsight_bank') != BANK or not post.get('completed_at'): raise ValueError('postprocess receipt mismatch')
    out = root/'out'
    source = check_path(post['transcript_json'], out)
    clean = check_path(post['clean_transcript'], out)
    ads = check_path(post['ads_manifest'], out)
    if clean != source.with_suffix('.clean.md') or ads != source.with_suffix('.ads.json'): raise ValueError('artifact mismatch')
    transcript = read_json(source)
    meta = transcript.get('meta',{})
    if meta.get('audio_sha256') != sha:
        # A later download of the same Episode took over this transcript (transcript.episode_base).
        # This audio may go once the replacement is fully verified and this document is gone.
        newer = meta.get('audio_sha256')
        if sha not in (meta.get('replaces_audio_sha256') or []) or not newer or newer == sha: raise ValueError('transcript audio hash mismatch')
        replacement = verify(root, newer)
        if not absent('documents/' + urllib.parse.quote(docid,safe='')): raise ValueError('replaced document still in Hindsight')
        return replacement
    segments = transcript.get('segments')
    if not isinstance(segments,list) or not segments or not any(isinstance(s,dict) and str(s.get('text','')).strip() for s in segments): raise ValueError('empty transcript')
    for p in (source.with_suffix('.md'), source.with_suffix('.srt'), ads, clean):
        if not check_path(p, out).stat().st_size: raise ValueError('empty artifact')
    read_json(ads)
    clean_bytes = clean.read_bytes()
    receipt = read_json(root/'hindsight-receipts'/receipt_name)
    response = receipt.get('response',{})
    opid = receipt.get('request_operation_id')
    if (receipt.get('document_id') != docid or receipt.get('content_sha256') != digest(clean_bytes)
        or response.get('success') is not True or response.get('bank_id') != BANK
        or response.get('operation_id') != opid or not re.fullmatch(r'[0-9a-f-]{36}',str(opid))): raise ValueError('retain receipt mismatch')
    operation = get('operations/' + urllib.parse.quote(opid,safe=''))
    result = operation.get('result_metadata') or {}
    if (operation.get('operation_id') != opid or operation.get('status') != 'completed'
        or result.get('document_id') != docid or not isinstance(result.get('unit_ids_count'),int)
        or result['unit_ids_count'] < 1 or result.get('extraction_errors_count') != 0): raise ValueError('operation not fully complete')
    remote = get('documents/' + urllib.parse.quote(docid,safe=''))
    if remote.get('id') != docid or remote.get('bank_id') != BANK or remote.get('original_text') != PREFIX + clean_bytes.decode('utf-8'): raise ValueError('stored document differs')
    # Catch replacement of downstream artifacts during remote checks.
    if clean.read_bytes() != clean_bytes or read_json(source).get('meta',{}).get('audio_sha256') != sha: raise ValueError('artifacts changed')
    return docid

def audit(root, event, **fields):
    p = root/'logs'/'audio-cleanup.jsonl'; p.parent.mkdir(parents=True,exist_ok=True)
    line = json.dumps({'time':datetime.datetime.now(datetime.timezone.utc).isoformat(),'event':event,**fields},ensure_ascii=False)
    with p.open('a',encoding='utf-8') as f:
        f.write(line+'\n'); f.flush(); os.fsync(f.fileno())
    print(line,flush=True)

def run(root, delete=False, min_age=AGE):
    root = pathlib.Path(root)
    if delete and min_age < AGE: raise ValueError('deleting needs the full minimum age')

    archive = root/'archive'
    if archive.is_symlink() or not archive.is_dir(): raise ValueError('archive missing or symlink')
    lockpath = root/'logs'/'audio-cleanup.lock'; lockpath.parent.mkdir(parents=True,exist_ok=True)
    with lockpath.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        dfd = os.open(archive, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            for name in sorted(os.listdir(dfd)):
                if pathlib.Path(name).suffix.lower() not in {'.mp3','.m4a','.wav','.ogg','.opus','.aac','.flac','.mp4','.webm'}: continue
                fd = None
                try:
                    fd = os.open(name, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=dfd)
                    before = os.fstat(fd)
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size == 0: raise ValueError('not a single-link regular file')
                    if time.time()-max(before.st_mtime,before.st_ctime) < min_age: raise ValueError('recent or active file')
                    h=hashlib.sha256()
                    while True:
                        chunk=os.read(fd,1024*1024)
                        if not chunk: break
                        h.update(chunk)
                    sha=h.hexdigest()
                    docid=verify(root,sha)
                    current=os.stat(name,dir_fd=dfd,follow_symlinks=False)
                    after=os.fstat(fd)
                    identity=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
                    if identity(before)!=identity(after) or identity(before)!=identity(current): raise ValueError('file changed')

                    audit(root,'eligible',file=name,sha256=sha,document_id=docid,mode='delete' if delete else 'dry-run')
                    if delete:
                        os.unlink(name,dir_fd=dfd); os.fsync(dfd)
                        audit(root,'deleted',file=name,sha256=sha,document_id=docid)
                except Exception as e:
                    audit(root,'skipped',file=name,reason=str(e))
                finally:
                    if fd is not None: os.close(fd)
        finally: os.close(dfd)

def main():
    ap=argparse.ArgumentParser(description='Delete archived audio whose Episode is verified in Hindsight.')
    ap.add_argument('--delete',action='store_true',help='delete eligible files (default: report only)')
    ap.add_argument('--ignore-age',action='store_true',help='also check files under a week old; report only, never with --delete')
    args=ap.parse_args()
    if args.delete and args.ignore_age: ap.error('--ignore-age is for dry runs only')
    try: run(ROOT,args.delete,0 if args.ignore_age else AGE)
    except Exception as e:
        print(f'cleanup failed: {e}',file=sys.stderr); return 1
    return 0
if __name__ == '__main__': sys.exit(main())