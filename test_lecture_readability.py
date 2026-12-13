import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
import remote_profile as profile
import lecture_render as lecture


PLOT = '''```figure
canvas -1 4.5 -1 7
grid
axes
point 0 3 #64748B | (0, 3)
```'''

TALL_BARS = '''```figure
canvas -1 11 -2 36
line 0 0 10.5 0 #94A3B8
rect 0.5 0 0.8 2 #93C5FD fill
rect 2.5 0 0.8 4 #93C5FD fill
rect 4.5 0 0.8 8 #93C5FD fill
rect 6.5 0 0.8 16 #93C5FD fill
rect 8.5 0 0.8 32 #93C5FD fill
text 1.1 -0.8 #111827 | n=1
text 3.1 -0.8 #111827 | n=2
text 5.1 -0.8 #111827 | n=3
text 7.1 -0.8 #111827 | n=4
text 9.1 -0.8 #111827 | n=5
```'''


class Readability(unittest.TestCase):
    def test_fixed_palette(self):
        raw = '''## 从图像读出速度

位移随时间均匀增加，速度等于位移变化量与时间变化量之比。

| 时间 $t$（秒） | 位移 $s$（米） |
|---|---|
| 0 | 2 |
| 4 | 10 |

> 先看坐标轴的单位，再读直线的斜率。起点的位移不是速度。

```figure
canvas -1 5 -1 12
grid
axes
seg 0 2 4 10 blue
point 4 10 | (4, 10)
```

$$v=\\frac{10-2}{4-0}=2\\,\\mathrm{m/s}$$'''
        out = ROOT / '_out' / 'theme-samples' / 'fixed-palette'
        colors = set()
        for index, title in enumerate(('位移图像：从两点求速度', '另一道完全不同的题目')):
            result = lecture.render(dict(title=title, raw=raw + '\n\n' + '补充说明。' * index,
                                         png=out / f'{index}.png', jpg=out / f'{index}.jpg'))
            self.assertEqual((result['mathErrors'], result['overflow']), ([], 0))
            self.assertGreater(result['mathCount'], 0)
            self.assertTrue(result['fontReady'])
            with Image.open(result['pages'][0]['png']) as image:
                rail, paper = image.getpixel((4, 4)), image.getpixel((image.width - 4, image.height - 4))
                self.assertNotEqual(rail, paper)
                colors.add((rail, paper))
        self.assertEqual(len(colors), 1)

    def render(self, name, raw, layout, *, multipage=True, paired_plot=False, answer_model=None, density='normal'):
        out = ROOT / '_out' / 'readability' / profile.PROFILE
        out.mkdir(parents=True, exist_ok=True)
        original = lecture._Browser.evaluate
        snapshot = {}
        if paired_plot:
            (out / (name + '.md')).write_text(raw, encoding='utf-8')

        def inspect(browser, expression, wait=False):
            if paired_plot and expression.startswith('window.composeLecture('):
                browser.ws.settimeout(15)
            result = original(browser, expression, wait)
            if expression.startswith('window.composeLecture('):
                snapshot.update(original(browser, '''(() => {
                    const all = selector => [...document.querySelectorAll(selector)];
                    const weights = selector => all(selector).map(node => getComputedStyle(node).fontWeight);
                    const lineCount = node => {
                        const range = document.createRange();
                        range.selectNodeContents(node);
                        return new Set([...range.getClientRects()].map(rect => Math.round(rect.top))).size;
                    };
                    return {titles:weights('.note-title'), headings:weights('.copy :is(h1,h2,h3,h4,h5,h6)'),
                        body:weights('.copy p:not(.translation),.copy li'),
                        sizes:all('.copy p:not(.translation),.copy li').map(node=>getComputedStyle(node).fontSize),
                        bodyFonts:all('.copy p:not(.translation)').map(node=>getComputedStyle(node).fontFamily.split(',')[0]),
                        strongFonts:all('.copy p strong').map(node=>getComputedStyle(node).fontFamily.split(',')[0]),
                        h2s:all('.copy h2').map(node=>node.textContent), h3s:all('.copy h3').map(node=>node.textContent),
                        kinds:all('.copy > p[class], .column > p[class]').map(node=>node.className),
                        leads:all('.copy strong.lead').map(node=>node.textContent),
                        glued:all('.copy .glue').map(node=>node.textContent),
                        sentences:all('.copy em.sentence').map(node=>node.textContent),
                        glosses:all('.copy .gloss').map(node=>node.textContent),
                        passages:all('.copy p.passage').length, translations:all('.copy p.translation').length,
                        latinFonts:[...new Set(all('.copy .en').map(node=>getComputedStyle(node).fontFamily.split(',')[0]))],
                        latinRuns:all('.copy .en').map(node=>node.textContent),
                        brands:all('.foot .brand').map(node=>node.textContent),
                        railBrands:all('.rail > .brand').map(node=>{
                            const box=node.getBoundingClientRect(), rail=node.closest('.rail').getBoundingClientRect();
                            return {text:node.textContent, topInset:box.top-rail.top};
                        }),
                        notices:all('.review-notice').length,
                        models:all('.answer-model').map(node=>{
                            const box=node.getBoundingClientRect(), sheet=node.closest('.sheet');
                            const frame=sheet.getBoundingClientRect(), rail=sheet.querySelector('.rail').getBoundingClientRect();
                            return {text:node.textContent, leftInset:box.left-rail.left, bottomInset:frame.bottom-box.bottom,
                                inFooter:node.parentElement.matches('.foot'), withinRail:box.right<=rail.right};
                        }),
                        pageFrames:all('.sheet').map(sheet=>({
                            short:sheet.classList.contains('short-note'),
                            width:sheet.querySelector('.copy').getBoundingClientRect().width,
                            rail:sheet.querySelector('.rail').getBoundingClientRect().width,
                            outline:getComputedStyle(sheet.querySelector('.outline')).display,
                            right:parseFloat(getComputedStyle(sheet).paddingRight)})),
                        formulaLeads:all('.sheet .copy > p, .sheet .column > p')
                            .filter(node=>/^(约去公因子并代入数据，得|因此|解得|代入得到|由此可得：)$/.test(node.textContent))
                            .map(node=>node.nextElementSibling?.matches('.display-math') || false),
                        orphanHeadings:all('.sheet .copy, .sheet .column')
                            .filter(node=>node.lastElementChild?.matches('h1,h2,h3,h4,h5,h6')).length,
                        outline:all('.sheet').map(sheet=>[...sheet.querySelectorAll('.outline li')]
                            .map(item=>(item.classList.contains('here')?'*':'')+item.textContent)),
                        scaled:all('.fit-box :is(ol,li,p)').length,
                        plots:all('.sheet figure.plot svg').length,
                        flowLabels:all('.sheet svg.flow-diagram').map(svg => {
                            const frame = svg.getBoundingClientRect();
                            const bounds = node => node.getBoundingClientRect();
                            const obstacles = [...svg.querySelectorAll('line')].map(bounds);
                            return [...svg.querySelectorAll('text')].map(label => {
                                const box = bounds(label);
                                const visible = box.width > 0 && box.left >= frame.left && box.right <= frame.right
                                    && box.top >= frame.top && box.bottom <= frame.bottom;
                                const clear = obstacles.every(rect => box.right < rect.left || box.left > rect.right
                                    || box.top > rect.bottom || box.bottom < rect.top);
                                obstacles.push(box);
                                return visible && clear ? label.textContent : null;
                            });
                        }),
                        plotWidths:all('.sheet figure.plot svg').map(svg => svg.querySelector('g')?.getBBox().width || 0),
                        pairedPlots:all('.sheet .visual-pair').map(pair => {
                            const text = pair.querySelector('.visual-copy').getBoundingClientRect();
                            const plot = pair.querySelector('figure.plot svg').getBoundingClientRect();
                            return text.right <= plot.left && text.bottom > plot.top && plot.bottom > text.top
                                && plot.width >= 100 && plot.height >= 100;
                        }),
                        numbers:all('.sheet ol').flatMap(list=>[...list.children].map((_,i)=>list.start+i)),
                        copy:all('.sheet .copy').map(node=>node.textContent).join(''),
                        labelLines:all('.sheet tbody tr td:first-child').map(lineCount),
                        termLines:all('.sheet td span.table-term').map(lineCount),
                        translationLines:all('.sheet td:nth-child(3)').map(lineCount),
                        rows:all('.sheet tbody tr').map(row=>row.cells[0].textContent)};
                })()'''))
            return result

        with (patch.object(lecture._Browser, 'evaluate', inspect), patch.object(tempfile, 'tempdir', str(out)),
              patch.dict(os.environ, REPLY_MODEL_LABEL='Codex', REPLY_LAYOUT=layout)):
            if density is None:
                os.environ.pop('REPLY_DENSITY', None)
            else:
                os.environ['REPLY_DENSITY'] = density
            start = time.monotonic()
            result = lecture.render(dict(raw=raw, title='平方数核验讲义', answer_model=answer_model,
                                         png=out/(name+'.png'), jpg=out/(name+'.jpg')))
        elapsed = time.monotonic() - start
        if paired_plot:
            self.assertLess(elapsed, 30)
            self.assertEqual(snapshot['plots'], 1)
            self.assertEqual(snapshot['pairedPlots'], [True])
        if multipage:
            self.assertGreater(result['pageCount'], 1)
        else:
            self.assertEqual(result['pageCount'], 1)
        self.assertEqual(result['layout'], layout)
        self.assertEqual(result['overflow'], 0)
        self.assertEqual(result['mathErrors'], [])
        self.assertEqual(len(snapshot['titles']), result['pageCount'])
        self.assertEqual(snapshot['titles'][0], '700')
        self.assertEqual(set(snapshot['body']), {'470'})
        reading = density in (None, 'reading')
        self.assertEqual(set(snapshot['sizes']), {'14px' if reading else '18px'})
        self.assertEqual(set(snapshot['bodyFonts']) - {'"Noto Serif SC Variable"'}, set())
        self.assertEqual(set(snapshot['strongFonts']) - {'"Noto Sans SC Variable"'}, set())
        self.assertEqual(snapshot['brands'], [])
        self.assertEqual([brand['text'] for brand in snapshot['railBrands']],
                         [] if reading else ['Codex'] * result['pageCount'])
        self.assertTrue(all(brand['topInset'] < 40 for brand in snapshot['railBrands']))
        self.assertEqual([model['text'] for model in snapshot['models']],
                         ['gpt-6.2-astra'] * result['pageCount'] if answer_model else [])
        self.assertTrue(all(model['inFooter'] and model['withinRail'] and model['leftInset'] < 30
                            and model['bottomInset'] < 40 for model in snapshot['models']))
        self.assertEqual(snapshot['notices'], 0 if answer_model or reading else result['pageCount'])
        self.assertEqual(snapshot['scaled'], 0)
        for frame in snapshot['pageFrames']:
            self.assertFalse(frame['short'])
            self.assertEqual(frame['width'], 933 if reading else 828)
            self.assertEqual(frame['rail'], 115 if reading else 168)
            self.assertEqual(frame['right'], 28 if reading else 58)
            self.assertNotEqual(frame['outline'], 'none')
        for output in result['pages']:
            with Image.open(output['png']) as page:
                self.assertEqual(page.size, (1920, 1080))
        print(profile.PROFILE, name, result['pageCount'], 'pages', f'{elapsed:.2f}s')
        return snapshot

    def test_default_reading_without_model(self):
        self.render('reading-no-model', '## 识别轨迹\n\n距离比固定。\n\n## 找直径\n\n确定内外分点。',
                    'single', density=None, multipage=False)

    def test_reading_density(self):
        raw = '\n\n'.join(f'## 第{index}讲\n\n' + '先判断距离比，再求轨迹方程。' * 15
                          + '\n\n代入得到\n\n$$(x-8)^2+y^2=16$$' for index in range(1, 9))
        for density in ('normal', None):
            data = self.render('density-' + (density or 'default'), raw, 'single', density=density,
                               answer_model='kedaya-ai/gpt-6.2-astra')
            self.assertEqual(data['copy'].count('先判断距离比'), 120)
            self.assertEqual(data['formulaLeads'], [True] * 8)
            if density == 'normal':
                original_pages = len(data['pageFrames'])
            else:
                self.assertLess(len(data['pageFrames']), original_pages)

    def test_formula_leads_follow_formula_across_page_boundaries(self):
        leads = ['约去公因子并代入数据，得', '因此', '解得', '代入得到', '由此可得：'] * 3
        formula = '$$\\begin{aligned}p_2&=p_1\\frac{T_0}{T_1}\\\\&=2.0\\times10^5\\times\\frac{288}{300}\\\\&=1.92\\times10^5\\,\\mathrm{Pa}\\end{aligned}$$'
        raw = '\n\n'.join('核对压强、体积和温度的单位，明确气体的状态与不变量。' * (index % 5 + 1)
                            + '\n\n### 计算压强\n\n' + lead + '\n\n' + formula for index, lead in enumerate(leads))
        for layout in ('single', 'columns'):
            with self.subTest(layout=layout):
                data = self.render('formula-leads-' + layout, raw, layout)
                self.assertEqual(data['formulaLeads'], [True] * len(leads))
                self.assertEqual(data['orphanHeadings'], 0)

    def test_terminal_plot_after_long_paragraph(self):
        lead = '这是一段足够长的普通文字用来触发图文并排布局超过十二个字符了。'
        data = self.render('prose-plot', lead + '\n\n' + PLOT, 'single', multipage=False, paired_plot=True)
        self.assertEqual(data['copy'].count(lead), 1)

    def test_solution_semantics(self):
        raw = '''**一、受力分析｜斜面上的物块**

质量为 $m$ 的物块沿斜面下滑（$g=10\\,\\mathrm{m/s^2}$），求加速度。

**第一步：分解重力。** 沿斜面分力为 $mg\\sin\\theta$，垂直斜面分力为 $mg\\cos\\theta$。

**例：** 若 $\\theta=37^\\circ$，则沿斜面分力为 $0.6mg$。

**答：** $a=g(\\sin\\theta-\\mu\\cos\\theta)$。

**易错：** 正压力不是 $mg$。

**二、知识清单**

- **牛顿第二定律。** 合力决定加速度。
- **滑动摩擦力。** $f=\\mu N$。'''
        data = self.render('solution', raw, 'single', multipage=False, answer_model='kedaya-ai/gpt-6.2-astra')
        self.assertEqual(data['h2s'], ['一、受力分析斜面上的物块', '二、知识清单'])
        self.assertEqual(data['kinds'], ['step', 'example', 'answer', 'caution'])
        self.assertEqual(data['leads'], ['第一步：分解重力。', '例：', '答：', '易错：', '牛顿第二定律。', '滑动摩擦力。'])
        self.assertTrue(any(text.startswith('（') and text.endswith('）') for text in data['glued']))
        self.assertEqual(data['outline'], [['*一、受力分析', '*二、知识清单']])

    def test_terminal_plot_after_math_paragraph(self):
        formula = '$1+2+3+4+5+6+7=28$'
        data = self.render('math-plot', formula + '\n\n' + PLOT, 'single', multipage=False, paired_plot=True)
        self.assertIn('28', data['copy'])
        self.assertNotIn('$', data['copy'])

    def test_plot_in_multipage_derivation(self):
        prose = ('逐项核对坐标并记录计算结果。' * 12 + '\n\n') * 12
        raw = prose + '$$y=2x+3$$\n\n' + PLOT + '\n\n$$y(0)=3$$\n\n核验完毕。'
        data = self.render('multipage-plot', raw, 'single', paired_plot=True, answer_model='kedaya-ai/gpt-6.2-astra')
        self.assertTrue(data['copy'].endswith('核验完毕。'))

    def test_tall_bar_chart_fills_canvas_width(self):
        data = self.render('tall-bars', '柱状图如下。\n\n' + TALL_BARS, 'single', multipage=False)
        self.assertGreaterEqual(min(data['plotWidths']), 300)

    def test_flow_labels_clear_lines_and_each_other(self):
        raw = '''水在植物体内的运输过程如下。

```figure
canvas 0 10 2 14
seg 1 12 6 12 blue
text 6.4 12 blue | 根毛吸收土壤中的水分
arrow 3.5 11.7 3.5 10.9 green | 水分向上运输
text 3.5 10.9 green | 茎中的导管
seg 1 10.2 6 10.2 blue
arrow 8.8 4 8.8 12 purple | 叶片蒸腾
```'''
        data = self.render('plant-flow', raw, 'single', multipage=False)
        self.assertEqual(data['flowLabels'], [['根毛吸收土壤中的水分', '水分向上运输', '茎中的导管', '叶片蒸腾']])

    def test_numbered_list(self):
        local = ROOT / '_out/default-live-20261202/answer.md'
        raw = local.read_text(encoding='utf-8') if local.is_file() else '\n\n'.join(
            f'{number}. ${number}^2={number**2}$。' + '逐步核对平方结果。' * 8 for number in range(1, 49))
        data = self.render('squares', raw, 'columns')
        self.assertEqual(data['numbers'], list(range(1, 49)))

    def test_chinese_terms_in_english_table(self):
        labels = ['学习方法', '环境保护', '团队合作']
        translation = '我们可以通过团队合作减少食物浪费，保护校园环境。' * 3
        table = '|话题|英文例句|中文意思|\n|---|---|---|\n' + '\n'.join(
            f'|{label}|Together we can reduce food waste at school.|{translation}|' for label in labels)
        data = self.render('english-topic-table', '英语写作例句。\n\n' + table, 'single', multipage=False)
        self.assertEqual(data['rows'], labels)
        self.assertEqual(data['labelLines'], [1] * len(labels))
        self.assertEqual(set(data['termLines']), {1})
        self.assertGreater(min(data['translationLines']), 1)
        self.assertEqual(data['copy'].count(translation), len(labels))

    def test_bilingual_sentences(self):
        raw = '''**一、应用文：按写信目的选句**

- **申请志愿岗位**　*I’d like to volunteer as a museum guide.* 我想申请担任博物馆志愿讲解员。
- **礼貌询问**　*Could you let me know whether I need to bring my own materials?* 注意 *whether* 后用陈述语序。

*My hands shook as I unfolded my notes. From the front row, my partner gave me a small nod.*

我展开讲稿时，双手发抖。搭档坐在前排，朝我轻轻点了点头。

这里 *my hands shook* 写紧张，Friday’s concert 的撇号要正常。'''
        data = self.render('bilingual', raw, 'single', multipage=False)
        self.assertEqual(data['h2s'], ['一、应用文按写信目的选句'])
        self.assertEqual(data['sentences'], ['I’d like to volunteer as a museum guide.',
                                             'Could you let me know whether I need to bring my own materials?'])
        self.assertEqual(data['glosses'], ['我想申请担任博物馆志愿讲解员。', '注意 whether 后用陈述语序。'])
        self.assertEqual((data['passages'], data['translations']), (1, 1))
        self.assertEqual(data['latinFonts'], ['"Source Serif 4 Variable"'])
        self.assertIn('Friday’s concert', data['latinRuns'])

    def test_long_prose_headings_and_table(self):
        headers = '\n\n'.join('#' * rank + ' 一级核验' for rank in range(1, 7))
        prose = 'English words 正文段落。' * 300
        table = '|编号|值|\n|---|---|\n' + '\n'.join(f'|{index}|English words|' for index in range(60))
        data = self.render('single', '# 标题\n\n' + headers + '\n\n' + prose + '\n\n' + table, 'single')
        self.assertIn(prose, data['copy'])
        self.assertEqual(data['headings'], ['700', '700', '650', '650', '650', '650'])
        self.assertEqual(data['rows'], [str(index) for index in range(60)])


if __name__ == '__main__':
    unittest.main()
