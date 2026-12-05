import fcntl, hashlib, json, os, pathlib, tempfile, threading, unittest, urllib.error, urllib.parse
from unittest.mock import patch


import audio_cleanup as c
import hindsight_save
import postprocess
from durable_queue import DurableQueue
from intake import Intake
from transcript import Transcript

class CleanupTests(unittest.TestCase):
 def setUp(self):
  self.t=tempfile.TemporaryDirectory(); self.root=pathlib.Path(self.t.name)
  for d in ['archive','out','logs','postprocess-receipts','postprocess-pending','hindsight-receipts','hindsight-pending']: (self.root/d).mkdir()
  self.audio=self.root/'archive'/'episode.mp3'; self.audio.write_bytes(b'synthetic audio')
  self.sha=hashlib.sha256(self.audio.read_bytes()).hexdigest(); self.doc='podcast:'+self.sha; self.key=hindsight_save.pending_name(self.doc); self.op='12345678-1234-1234-1234-123456789abc'
  self.source=self.root/'out'/'episode.json'; self.clean=self.root/'out'/'episode.clean.md'; self.ads=self.root/'out'/'episode.ads.json'
  self.source.write_text(json.dumps({'meta':{'audio_sha256':self.sha},'segments':[{'text':'hello'}]})); self.clean.write_text('clean transcript\n'); self.ads.write_text('{}'); self.source.with_suffix('.md').write_text('raw'); self.source.with_suffix('.srt').write_text('srt')
  (self.root/'postprocess-receipts'/f'{self.sha}.json').write_text(json.dumps({'audio_sha256':self.sha,'hindsight_bank':c.BANK,'completed_at':'yes','transcript_json':str(self.source),'clean_transcript':str(self.clean),'ads_manifest':str(self.ads)}))
  (self.root/'hindsight-receipts'/self.key).write_text(json.dumps({'document_id':self.doc,'content_sha256':c.digest(self.clean.read_bytes()),'request_operation_id':self.op,'response':{'success':True,'bank_id':c.BANK,'operation_id':self.op}}))
  self.operation={'operation_id':self.op,'status':'completed','result_metadata':{'document_id':self.doc,'unit_ids_count':1,'extraction_errors_count':0}}
  self.remote={'id':self.doc,'bank_id':c.BANK,'original_text':c.PREFIX+self.clean.read_text()}
  self.get=patch.object(c,'get',side_effect=lambda p:self.operation if p.startswith('operations/') else self.remote); self.get.start()
  self.clock=patch.object(c.time,'time',return_value=os.stat(self.audio).st_ctime+c.AGE+10); self.clock.start()
 def tearDown(self): self.get.stop(); self.clock.stop(); self.t.cleanup()
 def runjob(self,delete=True): c.run(self.root,delete)
 def test_dry_run(self): self.runjob(False); self.assertTrue(self.audio.exists())
 def test_valid_deletes_fixture_only(self): self.runjob(); self.assertFalse(self.audio.exists())
 def test_pending(self): (self.root/'postprocess-pending'/f'{self.sha}.json').write_text('{}'); self.runjob(); self.assertTrue(self.audio.exists())
 def test_operation_failed(self): self.operation['status']='failed'; self.runjob(); self.assertTrue(self.audio.exists())
 def test_operation_no_units(self): self.operation['result_metadata']['unit_ids_count']=0; self.runjob(); self.assertTrue(self.audio.exists())
 def test_remote_mismatch(self): self.remote['original_text']='wrong'; self.runjob(); self.assertTrue(self.audio.exists())
 def test_api_down(self): self.get.stop(); self.get=patch.object(c,'get',side_effect=OSError('down')); self.get.start(); self.runjob(); self.assertTrue(self.audio.exists())
 def test_changed_audio(self): self.audio.write_bytes(b'different'); self.runjob(); self.assertTrue(self.audio.exists())
 def test_missing_transcript(self): self.source.unlink(); self.runjob(); self.assertTrue(self.audio.exists())
 def test_wrong_transcript_hash(self): self.source.write_text(json.dumps({'meta':{'audio_sha256':'bad'},'segments':[{'text':'hello'}]})); self.runjob(); self.assertTrue(self.audio.exists())
 def test_recent(self): self.clock.stop(); self.clock=patch.object(c.time,'time',return_value=os.stat(self.audio).st_ctime); self.clock.start(); self.runjob(); self.assertTrue(self.audio.exists())
 def test_symlink(self): self.audio.unlink(); os.symlink(self.clean,self.audio); self.runjob(); self.assertTrue(self.clean.exists())
 def test_hardlink(self): os.link(self.audio,self.root/'outside'); self.runjob(); self.assertTrue(self.audio.exists())
 def test_inbox_untouched(self): (self.root/'inbox').mkdir(); f=self.root/'inbox'/'failed.mp3'; f.write_bytes(b'failed'); self.runjob(); self.assertTrue(f.exists())
 def test_receipt_corrupt(self): (self.root/'hindsight-receipts'/self.key).write_text('{'); self.runjob(); self.assertTrue(self.audio.exists())
 def test_archiving_waits_while_the_cleanup_runs(self):
  # Both sides must use the same lock file: Intake.finish may not replace archive/<name>
  # between the cleanup verifying that file and deleting it.
  intake=Intake(self.root); intake.accept(b'new synthetic audio',raw_name='other.mp3'); job=intake.next_job()
  checking=threading.Event(); proceed=threading.Event(); real_verify=c.verify
  def slow_verify(root,sha): checking.set(); proceed.wait(5); return real_verify(root,sha)
  with patch.object(c,'verify',side_effect=slow_verify):
   cleanup=threading.Thread(target=self.runjob,args=(False,)); cleanup.start()
   self.assertTrue(checking.wait(5))
   archiver=threading.Thread(target=intake.finish,args=(job,True)); archiver.start(); archiver.join(0.3)
   self.assertTrue(archiver.is_alive()); self.assertFalse((self.root/'archive'/'other.mp3').exists())
   proceed.set(); cleanup.join(5); archiver.join(5)
  self.assertFalse(archiver.is_alive()); self.assertEqual((self.root/'archive'/'other.mp3').read_bytes(),b'new synthetic audio')
 def test_skipped_episode_keeps_its_audio(self):
  receipt=self.root/'postprocess-receipts'/f'{self.sha}.json'; data=json.loads(receipt.read_text()); data['skipped']='no speech in the transcript'; receipt.write_text(json.dumps(data))
  self.runjob(); self.assertTrue(self.audio.exists())
  self.assertIn('not retained: no speech', (self.root/'logs'/'audio-cleanup.jsonl').read_text())
 def test_ignore_age_reports_recent_files_and_never_deletes(self):
  self.clock.stop(); self.clock=patch.object(c.time,'time',return_value=os.stat(self.audio).st_ctime); self.clock.start()
  c.run(self.root,False,0); self.assertTrue(self.audio.exists())
  self.assertIn('"eligible"', (self.root/'logs'/'audio-cleanup.jsonl').read_text())
  with self.assertRaises(ValueError): c.run(self.root,True,0)
  self.assertTrue(self.audio.exists())
 def _superseded(self, old_document_status=404, chain=True):
  # A second download of the Episode took over the transcript: the fixture's files now
  # belong to self.sha, and an older audio file (old.mp3) is the one it replaced.
  old=self.root/'archive'/'old.mp3'; old.write_bytes(b'first download'); oldsha=hashlib.sha256(b'first download').hexdigest()
  if chain: self.source.write_text(json.dumps({'meta':{'audio_sha256':self.sha,'replaces_audio_sha256':[oldsha]},'segments':[{'text':'hello'}]}))
  (self.root/'postprocess-receipts'/f'{oldsha}.json').write_text(json.dumps({'audio_sha256':oldsha,'hindsight_bank':c.BANK,'completed_at':'yes','transcript_json':str(self.source),'clean_transcript':str(self.clean),'ads_manifest':str(self.ads)}))
  olddoc='podcast:'+oldsha
  def api(p):
   if p=='documents/'+urllib.parse.quote(olddoc,safe=''):
    if old_document_status==404: raise urllib.error.HTTPError(p,404,'not found',None,None)
    return {'id':olddoc}
   return self.operation if p.startswith('operations/') else self.remote
  self.get.stop(); self.get=patch.object(c,'get',side_effect=api); self.get.start()
  return old
 def test_replaced_download_goes_once_the_replacement_verifies_and_its_document_is_gone(self):
  old=self._superseded(); self.runjob(); self.assertFalse(old.exists()); self.assertFalse(self.audio.exists())
 def test_replaced_download_stays_while_its_document_is_in_hindsight(self):
  old=self._superseded(old_document_status=200); self.runjob(); self.assertTrue(old.exists()); self.assertFalse(self.audio.exists())
  self.assertIn('replaced document still in Hindsight',(self.root/'logs'/'audio-cleanup.jsonl').read_text())
 def test_replaced_download_stays_while_the_replacement_does_not_verify(self):
  old=self._superseded(); self.remote['original_text']='wrong'; self.runjob(); self.assertTrue(old.exists())
 def test_audio_the_transcript_does_not_name_as_replaced_stays(self):
  old=self._superseded(chain=False); self.runjob(); self.assertTrue(old.exists())
  self.assertIn('transcript audio hash mismatch',(self.root/'logs'/'audio-cleanup.jsonl').read_text())
 def test_cleanup_refuses_locked_archive(self):
  with (self.root/'logs'/'audio-cleanup.lock').open('a') as lock:
   fcntl.flock(lock,fcntl.LOCK_EX)
   with self.assertRaises(BlockingIOError): self.runjob()
  self.assertTrue(self.audio.exists())


def test_receipts_written_by_the_pipeline_pass_the_cleanup_check(tmp_path, monkeypatch):
    """Clean, retain and archive one Episode with the real pipeline code (model and Hindsight
    faked), then run the cleanup over it: every Receipt field, file name and the stored
    document text must be what the cleanup expects, or the audio would never be deleted."""
    root = tmp_path
    logs = []
    for module in (postprocess, hindsight_save):
        monkeypatch.setattr(module, "log", logs.append)
    monkeypatch.setattr(postprocess, "QUEUE", DurableQueue(
        root / "postprocess-pending", root / "postprocess-receipts", logs.append))
    monkeypatch.setattr(hindsight_save, "QUEUE", DurableQueue(
        root / "hindsight-pending", root / "hindsight-receipts", logs.append))
    monkeypatch.setenv("PA_CLEAN_RETRIES", "0")
    monkeypatch.setenv("PA_CLEAN_FALLBACK_MODELS", "")

    audio = b"synthetic episode audio"
    sha = hashlib.sha256(audio).hexdigest()
    segments = [{"start": 0.0, "end": 2.0, "text": "Welcome to the show."},
                {"start": 2.0, "end": 4.0, "text": "Today we talk about statistics."}]
    transcript = Transcript(root / "out" / "show" / "ep.json",
                            {"title": "Ep", "show": "Show", "audio_sha256": sha}, segments)
    transcript.save_raw()
    postprocess.queue(transcript.json_path)

    stored = {}

    def hindsight(url, body, timeout):
        request = json.loads(body)
        stored["text"] = request["items"][0]["content"]
        stored["document_id"] = request["items"][0]["document_id"]
        return 200, json.dumps({"success": True, "bank_id": hindsight_save.BANK_ID,
                                "operation_id": request["operation_id"]})

    no_ads = lambda prompt, model: json.dumps({"ad_segment_ids": []})
    assert postprocess.flush(ask_model=no_ads, post=hindsight) == 0
    (root / "archive").mkdir()
    (root / "archive" / "ep.mp3").write_bytes(audio)

    receipt = json.loads((root / "hindsight-receipts" /
                          hindsight_save.pending_name(f"podcast:{sha}")).read_text())
    operation_id = receipt["request_operation_id"]

    def api(path):
        if path.startswith("operations/"):
            return {"operation_id": operation_id, "status": "completed",
                    "result_metadata": {"document_id": stored["document_id"],
                                        "unit_ids_count": 2, "extraction_errors_count": 0}}
        return {"id": stored["document_id"], "bank_id": hindsight_save.BANK_ID,
                "original_text": stored["text"]}

    week_later = os.stat(root / "archive" / "ep.mp3").st_ctime + c.AGE + 10
    with patch.object(c, "get", side_effect=api), patch.object(c.time, "time", return_value=week_later):
        c.run(root, delete=True)
    audit = (root / "logs" / "audio-cleanup.jsonl").read_text()
    assert '"deleted"' in audit, audit
    assert not (root / "archive" / "ep.mp3").exists()


if __name__ == '__main__':
    unittest.main()