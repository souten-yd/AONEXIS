import asyncio, wave, traceback
from app.workflows import asr, cpu_reranker as r
from app.speech import haas15, irodori_native as n, router
from app.models_mgmt import llama, role_presets
from app.config import data_dir
class Job:
    last=''
    def set_progress(self,msg,*a,**kw):
        if self.last!=msg: print(msg);self.last=msg
    def log(self,msg,*a,**kw):print(str(msg).split('?')[0][:300])
j=Job()
async def asr_test():
    await asr.install_auto(j)
    assert asr.auto_ready()
    for e in ['haas','parakeet-en','auto-ja-en']:
        await asr.smoke_sherpa(e,data_dir())
        print('OK',e)
async def v15():
    await haas15.install(j)
    assert haas15.ready()
    wav=data_dir()/'silence.wav'
    with wave.open(str(wav),'wb') as f:
        f.setparams((1,2,16000,0,'NONE',''));f.writeframes(bytes(32000))
    await haas15.transcribe(wav,data_dir())
async def bge():
    assert llama.is_installed()
    result=await role_presets.install(j,'bge-m3')
    assert llama.find_role_instance('embedding')
    print(result['alias'])
async def main():
    print([e['id'] for e in router.engines()['engines']])
    failed=[]
    for name,call in [('ruri',lambda:r.install(j,'ruri-reranker')),('BGE',bge),('irodori',lambda:n.install(j)),('haas15',v15),('sherpa',asr_test)]:
        print('START',name)
        try:
            await call()
            print('PASS',name)
        except Exception:
            for line in traceback.format_exc().splitlines():print(line.split('?')[0][:400])
            failed.append(name)
        finally:await r.shutdown()
    assert not failed,failed
asyncio.run(main())
