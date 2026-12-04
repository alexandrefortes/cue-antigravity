import { spawn } from "node:child_process";
import { readFileSync, realpathSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";

type Args = Record<string, unknown>;
const bridgeVersion = "0.3.1";
const binding = JSON.parse(readFileSync(new URL("./binding.json", import.meta.url), "utf8"));
if (!/^[a-f0-9]{24}$/.test(binding.project)) throw Error("Vínculo do cue inválido");
const canonical = (p: string) => {
  const value = realpathSync.native(p);
  return process.platform === "win32" ? value.toLowerCase() : value;
};
const expected = canonical(binding.root);
const docker = process.platform === "win32" ? join(process.env.ProgramFiles!, "Docker", "Docker", "resources", "bin", "docker.exe") : "docker";
const string = {type:"string"};
const integer = {type:"integer"};
const task = {task:string};
const tool = (name:string, description:string, properties:Args, required:string[]) =>
  ({name, description, inputSchema:{type:"object", properties, required, additionalProperties:false}});
const delegation = {adapter:{enum:["cue-antigravity"]},key:string,goal:string,
  scope:{enum:["investigate","propose","fix"]},expected:string,previous:string,
  access:{enum:["project","text_only"],description:"project abre fontes sob demanda. text_only usa apenas o texto enviado. Réplicas herdam o acesso."},
  required_evidence:{type:"array",items:{enum:["git","test"]},uniqueItems:true,
    description:"Exija git, test ou ambos quando o pedido precisar de verificação. Um teste com saída diferente de zero conta como executado."},
  references:{type:"array",items:string,description:"Caminhos relativos concretos para abrir arquivos ignorados elegíveis ou arquivos distribuídos do próprio Cue. .agents/ e .codex/ na raiz são descobertos recursivamente."},
  model:{type:"string",description:"Identificador do modelo do Antigravity, conforme models."},
  effort:{type:"string",description:"Nível de raciocínio oferecido para esse modelo."}};
const required = ["key","goal","scope","expected"];
const delegationPolicy = "Por padrão, o Antigravity faz o trabalho delegado e confere as evidências. " +
  "O Codex responde com o parecer, sem reler fontes locais ou web. Só faça análise própria se o pedido exigir comparação e aproveite a que já existir.";
const tools = [
  tool("info","Conferir versão, vínculo com o projeto e caminho da ponte efetivamente carregada.",{},[]),
  tool("consult",delegationPolicy + " Envie objetivo, referências e evidência esperada. Aguarde esta chamada sem consultar progresso. Para uma lacuna no parecer, peça complemento com previous.",delegation,required),
  tool("delegate","Enfileirar tarefas paralelas. Delegue a análise e a conferência das evidências ao Antigravity. Aguarde cada ID com await_result. Para uma tarefa use consult.",delegation,required),
  tool("await_result","Aguardar passivamente o parecer compacto de uma tarefa existente ou uma aprovação pendente.",task,["task"]),
  tool("models","Descobrir os modelos e níveis de esforço anunciados pela CLI do Antigravity para este projeto.",{},[]),
  tool("list","Reencontrar tarefas deste projeto.",{state:string},[]),
  tool("status","Consultar sessão, último evento, limpeza e aprovação.",task,["task"]),
  tool("wait","Aguardar eventos após o cursor, até 15 segundos.",{...task,cursor:integer,seconds:{type:"integer",minimum:0,maximum:15}},["task"]),
  tool("result","Ler parecer, evidências Git, testes e referência de proposta.",task,["task"]),
  tool("cancel","Cancelar o pedido identificado.",task,["task"]),
  tool("decision","Entregar decisão assinada pela pessoa para esta operação.",{id:string,decision:{enum:["allow","deny"]},signature:string},["id","decision","signature"]),
  tool("patch","Inspecionar um resumo da proposta. Para conteúdo integral use inspect com full=true. Também permite incorporar, retomar ou descartar.",{...task,id:string,action:{enum:["inspect","apply","resume","discard"]},full:{type:"boolean"}},["task","id","action"]),
];
function invoke(argv:string[], input="", timeout=35000):Promise<string> {
  return new Promise((resolve,reject) => {
    const child = spawn(docker,argv,{windowsHide:true,stdio:"pipe",timeout});
    const chunks:Buffer[] = [];
    let size = 0;
    child.stdout.on("data",chunk => {
      size += chunk.length;
      if (size>128*1024*1024) child.kill();
      else chunks.push(chunk);
    });
    child.stderr.resume();
    child.stdin.on("error",()=>{});
    child.on("error",reject);
    child.on("close",code => code===0 ? resolve(Buffer.concat(chunks).toString().trim()) :
      reject(Error("Serviço cue indisponível. Confira Docker Desktop e a instalação do projeto.")));
    child.stdin.end(input);
  });
}
async function rpc(name:string,args:Args) {
  const rows = await invoke(["ps","-a","--no-trunc","--format","{{.ID}} {{.Names}} {{.State}}",
    "--filter","label=io.cue.project="+binding.project,"--filter","label=io.cue.role=service"]);
  const ids = rows.split("\n").filter(Boolean).map(line=>line.trim().split(/\s+/))
    .filter(([id,name,state])=>!(state==="exited" && name==="cue-rollback-"+binding.project+"-"+id.slice(0,12)));
  const id = ids.length===1 ? ids[0][0] : "";
  if (!/^[a-f0-9]{64}$/.test(id)) throw Error("Esperado um único serviço cue para este projeto");
  const reply = JSON.parse(await invoke(["exec","-i",id,"python","-m","cue.service","rpc"],
    JSON.stringify({project:binding.project,tool:name,args})+"\n",
    ["consult","await_result"].includes(name) ? 950000 : name==="models" ? 45000 : 35000));
  if (reply.error) throw Error(reply.error);
  if (name==="info") {
    if (reply.ok.project!==binding.project) throw Error("O serviço respondeu com outro projeto");
    return {...reply.ok,bridge_version:bridgeVersion,loaded_package:packageDir,package:binding.package,marketplace:binding.marketplace};
  }
  return reply.ok;
}
const send = (obj:Args) => process.stdout.write(JSON.stringify({jsonrpc:"2.0",...obj})+"\n");
// Desktop launches local servers in the version cache and currently sends no MCP roots.
// Each installation has a project-specific catalog or package name. Accept its own exact
// cache location; arbitrary cwd and model-supplied project arguments cannot select a service.
const packageDir = canonical(fileURLToPath(new URL(".",import.meta.url)));
const sourceDir = join(expected,"plugins","cue-antigravity");
const packageParent = dirname(packageDir);
const marketDir = dirname(packageParent);
const cacheDir = dirname(marketDir);
const installed = canonical(process.cwd())===packageDir &&
  basename(packageParent)===binding.package && basename(marketDir)===binding.marketplace &&
  basename(cacheDir)==="cache" && basename(dirname(cacheDir))==="plugins" &&
  (binding.package==="cue-"+binding.project || binding.marketplace==="cue-"+binding.project);
const fromSource = packageDir===sourceDir && canonical(process.cwd())===expected;
function registered() {
  try {
    const current = JSON.parse(readFileSync(join(sourceDir,"binding.json"),"utf8"));
    return canonical(sourceDir)===sourceDir && current.project===binding.project &&
      current.package===binding.package && current.marketplace===binding.marketplace && canonical(current.root)===expected;
  } catch { return false; }
}
let rootSupport = false;
let rootSequence = 0;
const rootRequests = new Map<string,(ok:boolean)=>void>();
async function projectMatches() {
  if (!registered() || !(installed || fromSource)) return false;
  if (!rootSupport) return true;
  const id = "cue-root-"+(++rootSequence);
  return new Promise<boolean>(resolve=>{
    const timer = setTimeout(()=>{rootRequests.delete(id);resolve(false);},3000);
    rootRequests.set(id,ok=>{clearTimeout(timer);resolve(ok);});
    send({id,method:"roots/list",params:{}});
  });
}
async function receive(m:any) {
  if (!m.method && rootRequests.has(m.id)) {
    const roots = m.result?.roots;
    let match = false;
    try {
      match = Array.isArray(roots) && roots.length===1 && canonical(fileURLToPath(roots[0].uri))===expected;
    } catch { /* Unknown or inaccessible root. */ }
    rootRequests.get(m.id)!(match);
    rootRequests.delete(m.id);
    return;
  }
  if (m.id===undefined) return;
  try {
    let result:unknown;
    if (m.method==="initialize") {
      rootSupport = !!m.params?.capabilities?.roots;
      const versions = ["2025-11-25","2025-06-18","2025-03-26","2024-11-05"];
      const requested = m.params?.protocolVersion;
      result = {protocolVersion:versions.includes(requested)?requested:versions[0],capabilities:{tools:{}},
                serverInfo:{name:"cue",version:bridgeVersion},
                instructions:delegationPolicy + " Use consult uma vez e aguarde o retorno da chamada. Para modelo e esforço veja models. Para a fila use list com {}."};
    } else if (m.method==="ping") result={};
    else if (m.method==="tools/list") result = {tools:await projectMatches()?tools:[]};
    else if (m.method==="tools/call") {
      if (!await projectMatches()) throw Error("Abra o projeto registrado no cue");
      if (!tools.some(t=>t.name===m.params?.name)) throw Error("Ferramenta desconhecida");
      try {
        const data = await rpc(m.params.name,m.params.arguments??{});
        result = {content:[{type:"text",text:JSON.stringify(data)}]};
      } catch(e) {
        result = {isError:true,content:[{type:"text",text:e instanceof Error?e.message:String(e)}]};
      }
    } else {
      send({id:m.id,error:{code:-32601,message:"Método desconhecido"}});
      return;
    }
    send({id:m.id,result});
  } catch(e) {
    send({id:m.id,error:{code:-32602,message:e instanceof Error?e.message:String(e)}});
  }
}
for await (const line of createInterface({input:process.stdin})) {
  try { void receive(JSON.parse(line)); }
  catch { send({id:null,error:{code:-32700,message:"JSON inválido"}}); }
}
