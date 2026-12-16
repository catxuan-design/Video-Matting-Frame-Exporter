"""Build a complete folder package. Never launches or replaces the installed app."""
from pathlib import Path
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parent


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def main():
    info = json.loads((ROOT / 'release.json').read_text(encoding='utf-8'))
    info['version'] = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
    (ROOT / 'release.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
    for p in list(ROOT.glob('*.py')) + list((ROOT / 'app').rglob('*.py')):
        ast.parse(p.read_text(encoding='utf-8-sig'), filename=str(p))
    build = ROOT / 'build_work' / uuid.uuid4().hex[:8]
    dist = build / 'dist'
    package = ROOT / 'dist_release' / info['version'] / info['exeName'][:-4]
    if package.exists():
        raise FileExistsError('Candidate exists; retain it or move it to Recycle Bin first: ' + str(package))
    build.mkdir(parents=True)
    parts = tuple(int(x) for x in info['version'].split('.')) + (0,)
    version_file = build / 'runtime_version.txt'
    version_file.write_text("VSVersionInfo(ffi=FixedFileInfo(filevers=" + repr(parts)
        + ",prodvers=" + repr(parts) + ",mask=0x3f,flags=0,OS=0x40004,fileType=1,subtype=0,date=(0,0)),"
        + "kids=[StringFileInfo([StringTable('040904B0',[StringStruct('ProductName'," + repr(info['displayName'])
        + "),StringStruct('FileVersion'," + repr(info['version']) + "),StringStruct('ProductVersion'," + repr(info['version'])
        + "),StringStruct('CompanyName','catxuan')])]),VarFileInfo([VarStruct('Translation',[1033,1200])])])", encoding='utf-8')
    os.environ['WEBUI_BUILD_VERSION_FILE'] = str(version_file)
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--workpath', str(build / 'pyinstaller'),
                    '--distpath', str(dist), str(ROOT / 'runtime.spec')], cwd=ROOT, check=True)
    package.mkdir(parents=True)
    shutil.copytree(dist / 'app_runtime', package / 'program')
    version = info['version'] + '.0'
    bi = build / 'BuildInfo.cs'
    q = lambda s: json.dumps(s, ensure_ascii=False)
    bi.write_text('using System.Reflection;\n'
                  + '[assembly: AssemblyVersion(' + q(version) + ')]\n'
                  + '[assembly: AssemblyFileVersion(' + q(version) + ')]\n'
                  + '[assembly: AssemblyTitle(' + q(info['displayName']) + ')]\n'
                  + '[assembly: AssemblyProduct(' + q(info['displayName']) + ')]\n'
                  + '[assembly: AssemblyCompany("catxuan")]\n'
                  + 'namespace FolderLauncher { internal static class BuildInfo {\n'
                  + 'internal const string DisplayName = ' + q(info['displayName']) + ';\n'
                  + 'internal const string Version = ' + q(info['version']) + '; } }\n', encoding='utf-8-sig')
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    subprocess.run([str(csc), '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
                    '/out:' + str(package / info['exeName']), '/win32icon:' + str(ROOT / info['icon']),
                    '/reference:System.Windows.Forms.dll', str(ROOT / 'src/bootstrap/Bootstrap.cs'), str(bi)], cwd=ROOT, check=True)
    readme = '请保留整个软件文件夹，双击 ' + info['exeName'] + ' 启动。\nprogram 是运行必需文件；源码目录用于后续维护和打包。\n'
    (package / 'README.txt').write_text(readme, encoding='utf-8-sig')
    files = {p.relative_to(package).as_posix(): sha(p) for p in sorted(package.rglob('*')) if p.is_file()}
    result = {'version': info['version'], 'architecture': 'folder-package', 'packageDir': str(package),
              'files': files, 'packageBytes': sum(p.stat().st_size for p in package.rglob('*') if p.is_file())}
    (ROOT / 'build-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'files'}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
