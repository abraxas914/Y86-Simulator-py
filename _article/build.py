"""Run python3 _article/build.py with Pandoc 3 to rebuild the static post."""
from pathlib import Path
import re,subprocess
here=Path(__file__).resolve().parent
post=here.parent/'blog/y86-lab/index.html'
body=subprocess.check_output(['pandoc','-f','markdown-smart','-t','html5','--mathml','--wrap=none',str(here/'y86-lab.md')],text=True)
plain=re.sub(r'<[^>]*>', '', body)
minutes=round(len(re.findall(r'[一-鿿]',plain))/350 + len(re.findall(r'[A-Za-z0-9_]+',plain))/200)
toc=''.join(f'<a class="level{level}" href="#{slug}">{heading}</a>' for level,slug,heading in re.findall(r'<h([23]) id="(.*?)">(.*?)</h[23]>',body))
body=body.replace('<table','<div class="scroll"><table').replace('</table>','</table></div>')
body=re.sub('<colgroup>.*?</colgroup>','',body,flags=re.S)
body=re.sub(r'<a href="https://abraxas914.github.io/Y86-Simulator-py/(#[^"]*)?"',r'<a target="_blank" rel="noopener" href="../../\1"',body)
post.parent.mkdir(parents=True,exist_ok=True)
post.write_text((here/'layout.html').read_text().replace('<!--MINUTES-->',str(minutes)).replace('<!--TOC-->',toc).replace('<!--BODY-->',body))
