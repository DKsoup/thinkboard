'use strict'
const {test} = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const {spawnSync} = require('node:child_process')
const {detectLanguage} = require('../bin/messages.cjs')
const cli = path.resolve(__dirname, '../bin/thinkboard.cjs')
const options = (vars = {}) => ({
  encoding: 'utf8',
  env: {PATH:process.env.PATH, ...vars},
  cwd: path.dirname(__dirname)
})

test('fallback is English for an unset, non-Chinese or invalid locale', () => {
  assert.equal(detectLanguage({}), 'en')
  for (const LANG of ['C','POSIX','C.UTF-8','en_GB','de_DE.UTF-8','zhish','  ']) {
    assert.equal(detectLanguage({LANG}), 'en', LANG)
  }
})

test('Chinese is opt-in even with a Chinese locale or an existing language override', () => {
  const vars = {LC_ALL:'zh_CN.UTF-8', THINKBOARD_LANG:'zh'}
  assert.equal(detectLanguage(vars),'en')
  for (const value of ['', '0', 'true', 'on', '01', ' 1']) {
    assert.equal(detectLanguage({...vars, THINKBOARD_ZH_BETA:value}),'en')
  }
  const result = spawnSync(process.execPath,[cli,'--help'],options({LANG:'zh_CN.UTF-8'}))
  assert.equal(result.status,0)
  assert.match(result.stdout,/Show installation/)
  assert.match(result.stdout,/THINKBOARD_ZH_BETA=1/)
  assert.doesNotMatch(result.stdout,/\p{Script=Han}/u)
})

test('Chinese Beta follows the locale and respects language overrides', () => {
  const beta = env => detectLanguage({...env, THINKBOARD_ZH_BETA:'1'})
  for (const LANG of ['zh','zh_CN.UTF-8','zh_TW.Big5','zh-Hans','zh-Hant-HK','ZH_SG','zh@custom']) {
    assert.equal(beta({LANG}), 'zh', LANG)
  }
  assert.equal(beta({LANG:'en',LANGUAGE:'zh:en'}),'zh')
  assert.equal(beta({LANG:'zh',LANGUAGE:'en:zh'}),'en')
  assert.equal(beta({LANG:'zh',LC_MESSAGES:'en_US'}),'en')
  assert.equal(beta({LANG:'en',LC_MESSAGES:'zh',LC_ALL:''}),'zh')
  assert.equal(beta({LC_ALL:'C',LC_MESSAGES:'zh'}),'en')
  assert.equal(beta({LC_ALL:'zh_CN',THINKBOARD_LANG:'en'}),'en')
  assert.equal(beta({LC_ALL:'C',THINKBOARD_LANG:'zh'}),'zh')
})

for (const lang of ['en','zh']) {
  const zh = lang === 'zh'
  const opts = options({LANG:'zh_CN.UTF-8', THINKBOARD_ZH_BETA:zh ? '1' : '0'})
  function run(args, status=0) {
    const result=spawnSync(process.execPath,[cli,...args],opts)
    assert.equal(result.status,status,result.stderr)
    assert.equal(status ? result.stdout : result.stderr,'')
    return status ? result.stderr : result.stdout
  }

  test(lang+' help, version and invalid arguments use the actual executable',()=>{
    const help=run(['--help'])
    assert.match(help,/^ThinkBoard  /)
    assert.ok(help.includes('thinkboard <'))
    assert.match(help,zh ? /查看安装版本/ : /Show installation/)
    assert.match(help, zh ? /忘记自动记录的主机/ : /Forget the automatic receiver/)
    assert.equal(run([]),help)
    assert.equal(run(['--version']).trim(),require('../package.json').version)
    for (const [args, enText, zhText] of [
      [['--wrong'], 'Unknown option --wrong','未知选项 --wrong'],
      [['setup','--host'], 'missing value for --host','选项 --host 缺少参数'],
      [['setup','--adapter','hciX'], 'Invalid adapter','适配器格式错误'],
      [['setup','--host','bad'], 'Invalid host address','主机地址格式错误'],
      [['status','--boot'], 'does not support --boot','不支持 --boot'],
      [['nothing'], 'Invalid command','命令无效']
    ]) {
      const msg=run(args,1)
      assert.ok(msg.includes(zh ? zhText : enText),msg)
      assert.equal(/\p{Script=Han}/u.test(msg),zh)
    }
  })

  test(lang+' status, previews, recovery and warnings use the same language',()=>{
    // Stub all external calls. No system services or device nodes are accessed.
    const result=spawnSync(process.execPath,['-e',`
      const cli=require('./bin/thinkboard.cjs')
      const home=require('node:path').join(process.cwd(),'tests','nonexistent')
      const env=cli.environment(home,(program,args)=>{
        if(program==='busctl') return 's "normal"'
        if(program==='systemctl' && args[1]==='show') return args[4]==='ActiveState'?'active':''
        throw Error('unexpected external call')
      })
      for(const args of [['status'],['recover'],['setup','--dry-run','--dedicated','--boot','--one-seat']]){
        cli.transaction(env,cli.parse(args),(_,cfg)=>{cfg.adapter='hci0';return []})
      }
    `],opts)
    assert.equal(result.status,0,result.stderr)
    assert.match(result.stdout,zh ? /未由此 CLI 安装/ : /not installed by this CLI/)
    assert.match(result.stdout,zh ? /服务 active\n模式 normal/ : /Service active\nMode normal/)
    assert.match(result.stdout,zh ? /无待恢复/ : /Nothing to recover/)
    assert.match(result.stdout,zh ? /强制注销桌面/ : /force desktop logout/)
    assert.match(result.stdout,zh ? /下次登录/ : /next login/)
    assert.equal(/\p{Script=Han}/u.test(result.stdout),zh)
  })

  test(lang+' helper receives the locale even when the environment is reset',()=>{
    const result=spawnSync(process.execPath,['-e',`
      const cli=require('./bin/thinkboard.cjs')
      const env=cli.environment('/unused',(program,args)=>{
        require('node:assert/strict').equal(program,'sudo')
        const r=require('node:child_process').spawnSync('python3',args.slice(2),{
          encoding:'utf8',env:{PATH:process.env.PATH,SUDO_UID:'0'}
        })
        require('node:assert/strict').equal(r.status,1,r.stderr)
        console.log(r.stderr.trim())
      })
      env.system('verify',{id:'dummy'})
    `],opts)
    assert.equal(result.status,0,result.stderr)
    assert.equal(result.stdout.trim(),zh?'请使用普通账户执行 setup。':'Run setup from a regular account.')
  })
}
