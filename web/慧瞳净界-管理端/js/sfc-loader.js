/* ============================================================
   sfc-loader.js — 迷你 SFC 运行时
   解析 <script type="text/x-vue" id="Xxx.vue"> 中的单文件组件源码：
   <template> / <script>(export default) / <style scoped>，
   编译为 Vue 组件选项并按文件名注册。仅服务本单文件原型。
   ============================================================ */
(function () {
  'use strict';

  const sources = {};   // name -> 源码
  const options = {};   // name -> 编译后的组件选项

  function collect() {
    document.querySelectorAll('script[type="text/x-vue"]').forEach(node => {
      const name = (node.id || '').replace(/^.*\//, '');
      sources[name] = node.textContent.replace(/^\n/, '');
    });
  }

  function hash(s) {
    let h = 0;
    for (let i = 0; i < s.length; i++) { h = (h * 31 + s.charCodeAt(i)) | 0; }
    return Math.abs(h).toString(36);
  }

  function parse(src) {
    src = src.replace(/<\\\//g, '</');
    const t0 = src.indexOf('<template>');
    const t1 = src.lastIndexOf('</template>');
    const tpl = t0 >= 0 && t1 > t0 ? src.slice(t0 + 10, t1) : '<div></div>';
    const script = (src.match(/<script>([\s\S]*?)<\/script>/) || [])[1] || '';
    const styleM = src.match(/<style([^>]*)>([\s\S]*?)<\/style>/) || [];
    return { tpl: tpl.trim(), script, style: styleM[2] || '', scoped: /scoped/.test(styleM[1] || '') };
  }

  function evalScript(name, script) {
    /* 支持 `import X from './X.vue'`（编译期解析为注册表查找）与 `export default {...}` */
    let code = script
      .replace(/^\s*import\s+(\w+)\s+from\s+'\.\/([^']+)';?\s*$/gm,
        (m, varName, file) => 'const ' + varName + ' = SFC.resolve(' + JSON.stringify(file) + ');')
      .replace(/^\s*import\s+\{\s*(\w+)\s*\}\s+from\s+'\.\/([^']+)';?\s*$/gm,
        (m, varName) => 'const ' + varName + ' = SFC.resolve(' + JSON.stringify(varName + '.vue') + ');')
      .replace(/export\s+default\s*/, 'return ');
    try {
      return new Function('SFC', 'Vue', code + '\n//# sourceURL=sfc/' + name)(SFC, Vue) || {};
    } catch (e) {
      console.error('[SFC] 脚本编译失败：' + name, e);
      return {};
    }
  }

  function injectStyle(name, css, scoped) {
    if (!css.trim()) return;
    /* scoped 以标记语义保留；单文件原型中样式按全局注入，类名均为组件前缀，无冲突 */
    if (scoped) css = '/* [' + name + ' scoped] */\n' + css;
    const st = document.createElement('style');
    st.textContent = css;
    document.head.appendChild(st);
  }

  function compileAll() {
    Object.keys(sources).forEach(name => {
      const p = parse(sources[name]);
      const opts = evalScript(name, p.script);
      opts.template = p.tpl;
      options[name] = opts;
      injectStyle(name, p.style, p.scoped);
    });
  }

  function resolve(file) {
    const name = file.replace(/^.*\//, '');
    return options[name] || (console.error('[SFC] 未找到组件：' + file), {});
  }

  function register(name, source) { sources[name] = source; }

  window.SFC = { collect, compileAll, resolve, register, sources, options };
})();
