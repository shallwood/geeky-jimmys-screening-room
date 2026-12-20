import subprocess
import unittest
import tempfile
import time
from pathlib import Path
import booth
import catalogue
import render
from screening import Session


def wait(predicate):
    for _ in range(500):
        if not predicate():
            return
        time.sleep(.03)
    raise AssertionError('background job timed out')


class TestCatalogue(unittest.TestCase):
    def test_sample_filter_and_local_labels(self):
        import json
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            files=['Sample.mkv','sAmPlE 1.mp4','Sample2.avi','Film.sample.mkv',
                   'Film_SAMPLE.mp4','Samples/Trailer.mp4','Sample/Clip.mp4',
                   'Sampler.mkv','Film/Feature.mkv','Film/Feature_other.mkv',
                   'Film/Wrong.1992.mp4','Other/Feature_other.mkv']
            for name in files:
                path=root/name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b'fixture')
            rules=root/'.screeningignore'
            self.assertEqual(len(catalogue.discover(root,{})),len(files))
            rules.write_text('# Ignore bonus files\n\nSample/\nSamples/\nword:Sample\nFilm/feature_OTHER.mkv\n')
            labels={'Film/Wrong.1992.mp4':'Correct (1982)'}
            with patch.dict('os.environ',CATALOGUE_OVERRIDES=json.dumps(labels)):
                mapping,rows=catalogue.index_files([(root,False)],{})
            self.assertEqual(set(mapping.values()),{root/n for n in
                ('Sampler.mkv','Film/Feature.mkv','Film/Wrong.1992.mp4','Other/Feature_other.mkv')})
            corrected=next(r for r in rows if r['title']=='Correct (1982)')
            self.assertEqual((corrected['year'],corrected['name']),(1982,'Correct (1982)'))
            self.assertTrue(all((root/n).exists() for n in files))
            rules.write_text('Trailer.mp4\n')
            scanned=catalogue.discover(root,{})
            self.assertIn(root/'Sample.mkv',scanned.values())
            self.assertIn(root/'Film/Feature_other.mkv',scanned.values())
            self.assertNotIn(root/'Samples/Trailer.mp4',scanned.values())

    def test_smb_tv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            movies,tv,extra=root/'movies',root/'tv',root/'smb-tv'
            rel=Path('Example/Season 1/S01E01.mkv')
            seed=movies/'Seed.mp4'
            for path in (seed,tv/rel,extra/rel,extra/rel.with_name('S01E02.mkv')):
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(b'test')
            s=Session('Seed',seed,'https://example.invalid')
            lib=s.library
            lib.root,lib.tv,lib.smb_tv=movies,tv,extra
            lib.render_root=root/'rendered'
            rendered=lib.render_root/'tv'/(str(rel)+'.mp4')
            rendered.parent.mkdir(parents=True)
            rendered.write_bytes(b'rendered')
            lib.scan(s)
            self.assertTrue(lib.snapshot(s)['smb_tv'])
            self.assertEqual(len(s.catalog),4)
            rows=[r for r in lib.items(s) if r.get('source')=='SMB TV']
            self.assertEqual(sorted(r['episode'] for r in rows),[1,2])
            self.assertTrue(all(r['kind']=='show' and r['season']==1 and not r['prepared'] for r in rows))
            self.assertEqual(lib.prep.ready[tv/rel],rendered)

    def test_second_movie_share(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            wd,smb=root/'wd',root/'smb'
            for path in (wd/'Same.mp4',smb/'Same.mp4',smb/'Series'/'One.mkv',
                         smb/'Series'/'Two.mkv',smb/'trashbox'/'Gone.mp4'):
                path.parent.mkdir(exist_ok=True,parents=True)
                path.write_bytes(b'test')
            s=Session('Same',wd/'Same.mp4','https://example.invalid')
            s.library.root,s.library.smb=wd,smb
            s.library.scan(s)
            self.assertEqual(len(s.catalog),4)
            self.assertEqual(s.catalog['Same'],wd/'Same.mp4')
            rows=[r for r in s.library.items(s) if r.get('source')=='SMB']
            self.assertEqual(len(rows),3)
            self.assertEqual(sum(r['group']=='Series' for r in rows),2)

    def test_names(self):
        root=Path('/test')
        for f,season,episode,end in [('Voyager/Season 1/STV 1x01 1x02 Caretaker.avi',1,1,2),
            ('Stargate/Season 1/Stargate.SG-1.S01E01-E02.Children.of.the.Gods.1080p.mkv',1,1,2),
            ('Example/Season 10/03 - Finale.mp4',10,3,None)]:
            d=catalogue.classify(root/f,root,True,set())
            self.assertEqual((d['season'],d['episode'],d['end']),(season,episode,end))

    def test_scan_and_prepare(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp).resolve()
            movies,tv,cache,out=[base/n for n in ['movies','tv','cache','rendered']]
            for d in (movies,tv,cache,out):
                d.mkdir()
            src=tv/'Test'/'Season 1'/'Test.S01E02.Clip.mkv'
            src.parent.mkdir(parents=True)
            avi=movies/'Other.avi'
            for file,codec in [(src,'libx264'),(avi,'mpeg4')]:
                subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=24',
                                '-f','lavfi','-i','sine=frequency=440','-t','2','-c:v',codec,'-c:a','ac3',str(file)],check=True)
            for n in ['One (2001)','Two (2003)']:
                p=movies/'Group'/n/(n+'.mp4')
                p.parent.mkdir(parents=True)
                p.write_bytes(b'test')
            (movies/'link.mp4').symlink_to(src)
            (movies/'empty.mp4').touch()
            s=Session('Other',avi,'https://example.invalid')
            lib=s.library
            lib.root,lib.tv,lib.render_root,lib.prep.cache=movies,tv,out,cache
            def call(action,**kw):
                code,data=booth.dispatch(s,dict(action=action,version=lib.version,**kw))
                self.assertEqual(code,200,data)
                return data
            call('login-scan')
            wait(lambda:lib.info['running'])
            self.assertFalse(lib.details)
            self.assertFalse(lib.checking)
            rows=call('catalogue')['items']
            self.assertEqual(len(rows),4)
            self.assertEqual(sum(t['group']=='Group' for t in rows),2)
            idx=next(i for i,t in enumerate(rows) if t['format']=='AVI')
            call('prepare',indices=[idx])
            wait(lambda:lib.prep.job.get('busy'))
            self.assertFalse(lib.prep.job.get('error'))
            self.assertTrue(call('start',title='Other')['basic'])
            self.assertEqual(booth.dispatch(s,{'action':'restart'})[0],409)
            call('resume')
            call('pause')
            call('stop')
            render.render(src,tv,out,'tv')
            lib.scan(s)
            items=call('catalogue')['items']
            episode=next(i for i,t in enumerate(items) if t['format']=='MKV')
            self.assertTrue(items[episode]['external'])
            call('batch',indices=[episode,episode])
            wait(lambda:lib.prep.job.get('busy'))
            self.assertEqual(len(s.queue),1)
            self.assertTrue(s.path.is_relative_to(out))
            self.assertTrue(call('status')['party'])
            self.assertFalse(s.basic)
            call('stop')
            src.unlink()
            lib.scan(s)
            self.assertEqual(lib.info['removed'],1)

    def test_saved_checks_and_copies(self):
        import os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,BOOTH_CACHE=folder):
            root=Path(folder).resolve()
            media=root/'movies'
            cache=root/'converted'
            media.mkdir()
            cache.mkdir()
            first=media/'First.mp4'
            second=media/'Second.mp4'
            sample=Path('test-media/sample.mp4').read_bytes()
            for path in (first,second):
                path.write_bytes(sample)
            def restart():
                s=Session('First',first,'https://example.invalid')
                self.addCleanup(s.history.db.close)
                s.library.root=media
                s.library.prep.cache=cache
                s.library.scan(s)
                self.assertIsNone(s.library.info['error'])
                return s
            def check(s,**selection):
                code,_=booth.dispatch(s,dict(action='check-media',version=s.library.version,**selection))
                wait(lambda:s.library.checking)
                return code
            s=restart()
            i=next(i for i,t in enumerate(s.library.records) if t['title']=='First')
            self.assertEqual(check(s,indices=[i]),200)
            expected=s.library.details[first]
            self.assertEqual(expected['requirement'],'Ready')
            self.assertEqual(expected['width'],320)
            self.assertNotIn(second,s.library.details)
            copy=s.library.prep.keys[first]
            copy.write_bytes(sample)
            with patch.object(catalogue.prepare,'inspect',side_effect=AssertionError) as probe:
                s=restart()
                row=next(t for t in booth.dispatch(s,dict(action='catalogue'))[1]['items'] if t['title']=='First')
                self.assertTrue(row['prepared'])
                self.assertEqual({k:row[k] for k in expected},expected)
                self.assertEqual(check(s,indices=[i]),409)
                probe.assert_not_called()
            self.assertEqual(s.history.db.execute('SELECT name FROM media_copies').fetchone()[0],copy.name)
            copy.unlink()
            s=restart()
            self.assertFalse(s.library.prep.ready)
            self.assertFalse(s.history.db.execute('SELECT * FROM media_copies').fetchall())
            self.assertEqual(s.library.details[first],expected)
            with patch.object(catalogue.prepare,'inspect',wraps=catalogue.prepare.inspect) as probe:
                self.assertEqual(check(s,all=True),200)
                self.assertEqual(probe.call_count,1)
                self.assertEqual(probe.call_args.args[0],second)
            st=first.stat()
            os.utime(first,ns=(st.st_atime_ns,st.st_mtime_ns+2000000000))
            s=restart()
            self.assertNotIn(first,s.library.details)
            self.assertIn(second,s.library.details)
            st=second.stat()
            second.write_bytes(sample+b'x')
            os.utime(second,ns=(st.st_atime_ns,st.st_mtime_ns))
            s.library.scan(s)
            self.assertFalse(s.library.details)
            with patch.object(catalogue.prepare,'inspect',side_effect=ValueError):
                self.assertEqual(check(s,indices=[i]),200)
            self.assertEqual(s.library.details[first]['requirement'],'Check failed')
            self.assertFalse(restart().library.details)
            self.assertEqual(s.history.db.execute('SELECT count(*) FROM media_checks').fetchone()[0],0)
            self.assertEqual(check(s,indices=[i]),200)
            with patch.object(catalogue,'index_files',side_effect=OSError):
                s.library.scan(s)
            self.assertTrue(s.library.info['error'])
            self.assertEqual(s.history.db.execute('SELECT count(*) FROM media_checks').fetchone()[0],1)
            first.unlink()
            s.library.scan(s)
            self.assertIsNone(s.library.info['error'])
            self.assertEqual(s.history.db.execute('SELECT count(*) FROM media_checks').fetchone()[0],0)

    def test_one_click(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            media=root/'movies'
            cache=root/'cache'
            cache.mkdir()
            media.mkdir()
            for name,audio in [('Direct.mp4','aac'),('Remux.mkv','aac'),('Audio.mp4','ac3'),('Legacy.avi','ac3')]:
                subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=24',
                    '-f','lavfi','-i','sine=frequency=440','-t','2','-c:v','mpeg4' if name.endswith('avi') else 'libx264',
                    '-c:a',audio,str(media/name)],check=True)
            s=Session('Direct',media/'Direct.mp4','https://example.invalid')
            lib=s.library
            lib.root=media
            lib.prep.cache=cache
            lib.scan(s)
            titles=[t['title'] for t in lib.records]
            def choose(action,*names):
                code,result=booth.dispatch(s,dict(action=action,version=lib.version,indices=[titles.index(n) for n in names]))
                self.assertEqual(code,200,result)
            self.assertFalse(lib.details)
            args=dict(action='check-media',indices=list(range(4)),version=lib.version)
            self.assertEqual(booth.dispatch(s,args)[0],200)
            wait(lambda:lib.checking)
            data=[info for _,info,_ in booth.dispatch(s,dict(args,action='media-details'))[1]['items']]
            requirements={t:d['requirement'] for t,d in zip(titles,data)}
            self.assertEqual(requirements,dict(Direct='Ready',Audio='Audio conversion',Remux='Remux',Legacy='Video conversion'))
            self.assertEqual(booth.dispatch(s,dict(args,indices=[-1]))[0],400)
            self.assertEqual(booth.dispatch(s,dict(args,action='prepare-selection',indices=[titles.index('Audio')]*2))[0],200)
            wait(lambda:lib.prep.background)
            self.assertFalse(s.token)
            self.assertEqual(len(lib.prep.ready),1)
            choose('play-selection','Direct')
            wait(lambda:lib.prep.job['busy'])
            self.assertEqual(s.state,'playing')
            self.assertEqual(s.path,media/'Direct.mp4')
            s.control('pause')
            token=s.token
            choose('queue-selection','Remux','Audio')
            # Audio was prepared above and can play before the pending remux.
            self.assertEqual(s.queue[0][0],'Audio')
            self.assertNotIn('Audio',[title for title,_ in lib.prep.pending])
            choose('queue-selection','Legacy')
            for title in ['Audio','Remux','Legacy']:
                wait(lambda:not s.queue)
                self.assertEqual(s.queue[0][0],title)
                path=s.queue[0][1]
                self.assertEqual(path.parent,cache)
                self.assertTrue(all(catalogue.prepare.inspect(path)[1:]))
                self.assertEqual(s.state,'paused')
                s.advance(force=True)
                s.control('pause')
            wait(lambda:lib.prep.job['busy'])
            self.assertEqual(s.token,token)
            s.command('stop')
            choose('play-selection','Legacy')
            wait(lambda:lib.prep.job['busy'])
            self.assertTrue(s.basic)
            self.assertEqual(len([p for p in cache.glob('*.mp4') if '.' not in p.stem]),3)
            s.command('stop')

    def test_resume_after_abrupt_exit(self):
        import sys
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / 'Playback.mp4'
            path.write_bytes(Path('test-media/sample.mp4').read_bytes())
            result=subprocess.run([sys.executable,'-B','-c',"""
import os, sys, time
from pathlib import Path
from screening import Session
os.environ['BOOTH_CACHE']=sys.argv[1]
s=Session('Sample',Path(sys.argv[2]),'https://example.invalid')
assert s.command('stream',title='Sample',party=True)[0]==200
s.control('resume')
s.offset=75
s.history.start(s)
while not s.history.last or s.history.last[1]<75:
    time.sleep(.05)
os._exit(17)
""",tmp,str(path)],timeout=12)
            self.assertEqual(result.returncode,17)
            with patch.dict('os.environ',BOOTH_CACHE=tmp):
                s=Session('Sample',path,'https://example.invalid')
            s.library.root=path.parent
            s.library.scan(s)
            history=booth.dispatch(s,dict(action='history'))[1]
            played=history['progress']['Sample']
            self.assertEqual(played['last_played'],history['recent'][0]['updated'])
            self.assertGreater(played['last_played'],0)
            saved=played['position']
            self.assertGreaterEqual(saved,75)
            index=next(i for i,t in enumerate(s.library.records) if t['file']==path.name)
            code,_=booth.dispatch(s,dict(action='play-selection',resume=True,
                version=s.library.version,indices=[index]))
            self.assertEqual(code,200)
            # The room token is set before run_queue restores the saved offset.
            wait(lambda:s.library.prep.job['busy'])
            self.assertTrue(s.token)
            self.assertAlmostEqual(s.position(),saved,delta=2)
            s.command('stop')

    def test_remember_show(self):
        from unittest.mock import patch
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            root=base/'tv'
            folder=root/'Series'
            folder.mkdir(parents=True)
            for ep in ('S01E01','S01E02','S02E01'):
                shutil.copyfile('test-media/sample.mp4',folder/(ep+'.mp4'))
            def session():
                with patch.dict('os.environ',BOOTH_CACHE=str(base)):
                    s=Session('Pilot',folder/'S01E01.mp4','https://example.invalid')
                s.library.root=root
                s.library.scan(s)
                return s
            def start(s,episodes):
                indices=[next(i for i,t in enumerate(s.library.records) if ep in t['file']) for ep in episodes]
                code,_=booth.dispatch(s,dict(action='play-selection',resume=True,
                    version=s.library.version,indices=indices))
                self.assertEqual(code,200)
                # The room token is set before the saved offset inside the same lock.
                def starting():
                    with s.lock:
                        return not s.token
                wait(starting)
            def stop(s):
                s.command('stop')
                wait(lambda:s.library.prep.job.get('busy'))
                s.history.db.close()
            show=['S01E01','S01E02','S02E01']
            s=session()
            start(s,[show[1]])
            s.offset=75
            stop(s)
            s=session()
            start(s,show)
            self.assertIn('S01E02',s.title)
            self.assertAlmostEqual(s.position(),75,delta=2)
            s.offset=s.duration
            stop(s)
            s=session()
            start(s,show)
            self.assertIn('S02E01',s.title)
            self.assertLess(s.position(),2)
            stop(s)
            s=session()
            start(s,show[:2])
            self.assertEqual(s.title,'Pilot')
            stop(s)

class LibraryLocations(unittest.TestCase):
    def test_import_edit_restore(self):
        import os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,BOOTH_CACHE=tmp):
            root=Path(tmp).resolve()
            mounts=[root/n for n in ('movies','tv','smb','smbtv','extra')]
            for d in mounts:d.mkdir()
            seed=mounts[0]/'Film.mp4'
            seed.write_bytes(b'example')
            show=mounts[0]/'Series'/'Example'/'Season 1'/'S01E02.mp4'
            show.parent.mkdir(parents=True)
            show.write_bytes(b'episode')
            film=mounts[4]/'Kids'/'Movie.mkv'
            film.parent.mkdir()
            film.write_bytes(b'film')
            def start():
                s=Session('Film',seed,'https://example.invalid')
                self.addCleanup(s.history.db.close)
                lib=s.library
                lib.root,lib.tv,lib.smb,lib.smb_tv,lib.extra=mounts
                lib.scan(s)
                return s
            s=start()
            lib=s.library
            settings=lib.settings()
            self.assertEqual([x['mount'] for x in settings['locations']],['movies','tv','smb','smb-tv'])
            self.assertEqual(booth.dispatch(s,dict(action='library-folders',mount='movies',folder=''))[1]['folders'],['Series'])
            rows=settings['locations']+[dict(name='Series',folder='Series',type='tv',mount='movies'),
                                        dict(name='Kids',folder='Kids',type='movies',mount='extra')]
            def save(items):
                with s.lock:
                    code=booth.dispatch(s,dict(action='library-save',revision=lib.location_revision,locations=items))[0]
                wait(lambda:lib.info['running'])
                return code
            self.assertEqual(save(rows),200)
            self.assertIsNone(lib.info['error'])
            self.assertEqual(len(s.catalog),3)
            self.assertEqual(next(x['group'] for x in lib.records if x['source']=='Series'),'Example')
            self.assertEqual(start().library.settings()['locations'],rows)
            self.assertEqual(save(rows+[dict(rows[0],name='Duplicate')]),400)
            self.assertEqual(save([dict(rows[0],folder='missing')]),200)
            self.assertTrue(lib.info['error'])
            self.assertEqual(lib.settings()['locations'],rows)
            self.assertEqual(len(s.catalog),3)
            s.token='active'
            self.assertEqual(save([rows[-1]]),200)
            self.assertEqual(lib.settings()['locations'],rows)
            self.assertEqual(s.catalog['Film'],seed)
            s.token=''
            self.assertEqual(save(rows[:4]),200)
            self.assertNotIn(film,s.catalog.values())
            self.assertTrue(film.is_file())

    def test_folder_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/'media'
            src.mkdir()
            (src/'link').symlink_to(root,target_is_directory=True)
            lib=catalogue.Catalogue({})
            lib.root=src
            for path in ('..','/','../media','link','.hidden','sub/../media'):
                with self.assertRaises(ValueError):lib.directory('movies',path)
            with self.assertRaises(ValueError):lib.directory('unknown','')
