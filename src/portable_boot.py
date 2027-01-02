"""GUI launcher target for the self-contained Windows distribution."""
import os
from pathlib import Path
import sys
import json
import subprocess
import ctypes
from perf_runtime import configure_threads
configure_threads()

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent.parent
os.environ.setdefault('LOL_PROBE',str(Path(os.environ['LOCALAPPDATA'])/'LOLHextechAssistant/run'))
os.environ.setdefault('LOL_NODE',str(ROOT/'runtime/node/node.exe'))
sys.path.insert(0,str(HERE))


def self_check(stage=None):
    # Only the private desktop check receives stage codes. Detailed standalone
    # diagnostics keep their original dictionary and no callback is required.
    if stage is not None:
        stage('E10')
    from PIL import Image,ImageDraw,ImageFont
    import mss,numpy,cv2
    import ocr_setup
    import panel_design
    import panel_tactical
    import ocr_cards
    from runtime_paths import node_executable
    if stage is not None:
        stage('E11')
    request={'heroId':112,'slots':[['超负荷'],['超凡邪恶'],['虚幻武器']]}
    call=subprocess.run([node_executable(),str(ROOT/'mvp/advise.js')],input=json.dumps(request),
        capture_output=True,encoding='utf-8',timeout=20,creationflags=0x08000000)
    if call.returncode:raise RuntimeError('本地推荐组件没有正常返回')
    event=json.loads(call.stdout)
    if stage is not None:
        stage('E12')
    panel=panel_design.render(event,'popup',1)
    font=panel_tactical.font(32,True,text='中文识别')
    image=Image.new('RGB',(500,100),'white')
    ImageDraw.Draw(image).text((25,20),'海克斯强化选择',font=font,fill='black')
    if stage is not None:
        stage('E13')
    probe=ocr_setup.probe_ocr()
    recognized=[r['text'] for r in ocr_cards.ocr_lines(image)] if probe.ready else []
    return {'ready':probe.ready and bool(recognized),'ocr':probe.state,'recognized':recognized,
            'python':str(Path(sys.executable)),'node':node_executable(),'panelSize':list(panel.size),
            'uiRevision':panel_design.UI_REVISION,'libraries':{'Pillow':Image.__file__,'numpy':numpy.__file__,'cv2':cv2.__file__},
            'sysPath':sys.path}


def main():
    if '--stop' in sys.argv:
        from runtime_paths import OUT
        OUT.mkdir(parents=True,exist_ok=True);(OUT/'STOP').touch()
        return 0
    if '--self-check' in sys.argv or '--check-report' in sys.argv:
        path=Path(os.environ['LOCALAPPDATA'])/'LOLHextechAssistant/environment-check.json'
        if '--check-report' in sys.argv:path=Path(sys.argv[sys.argv.index('--check-report')+1])
        try:result=self_check()
        except Exception as error:result={'ready':False,'error':str(error)}
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        if '--check-report' not in sys.argv:
            ctypes.windll.user32.MessageBoxW(None,'环境检查通过，可以启动助手。' if result.get('ready') else '环境尚未就绪。请启动助手，按窗口提示完成中文识别组件检查。','海斗小抄环境检查',0x40 if result.get('ready') else 0x30)
        return 0 if result.get('ready') else 2
    import launch
    return launch.main()


if __name__=='__main__':sys.exit(main())
