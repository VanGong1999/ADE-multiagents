import {useState} from "react";
import {useI18n} from "../i18n";

import mlxPresets from "./mlxPresets.json";

const presets=[
  ["glm","GLM-OCR","zai-org/GLM-OCR"],
  ["hunyuan","HunyuanOCR","tencent/HunyuanOCR"],
  ["paddle","PaddleOCR-VL","PaddlePaddle/PaddleOCR-VL"],
  ["custom","",""],
] as const;

// Configuration is downloaded locally. A web session cannot enable an inference endpoint.
export function ModelSetup(){
  const {t}=useI18n();
  const [choice,select]=useState("0");
  const [ready,setReady]=useState(false);
  const mlx=mlxPresets.filter(m=>choice==="mlx_all"||choice===m.alias);
  const [preset,name,model]=presets[Number(choice)]??presets[0];
  return <details className="panel model-setup">
    <summary>{t("models.add")}</summary>
    <p>{t("models.help")}</p>
    <form key={choice} onChange={()=>setReady(false)} onSubmit={event=>{
      event.preventDefault();
      const fields=new FormData(event.currentTarget);
      const read=(key:string)=>String(fields.get(key)??"").trim();
      const spec={alias:read("alias"),preset,name:read("name"),model:read("model"),port:Number(read("port")),
        max_tokens:read("max_tokens")?Number(read("max_tokens")):undefined,
        timeout_s:read("timeout_s")?Number(read("timeout_s")):undefined,
        version:read("version"),prompt:read("prompt")||undefined,token_env:read("token_env")||undefined};
      const models=mlx.length?mlx.map(m=>({...m,port:spec.port})):[spec];
      const url=URL.createObjectURL(new Blob([JSON.stringify({models},null,2)+"\n"],{type:"application/json"}));
      const link=document.createElement("a");
      link.href=url;
      link.download="ocr-models.json";
      link.click();
      window.setTimeout(()=>URL.revokeObjectURL(url),10000);
      setReady(true);
    }}>
      <label>{t("models.preset")}
        <select value={choice} onChange={e=>select(e.target.value)}>
          {presets.map(([id,label],i)=><option value={i} key={id}>{label||t("models.other")}</option>)}
          <optgroup label="Apple Silicon · MLX">
            {mlxPresets.map(m=><option key={m.alias} value={m.alias}>{m.name}</option>)}
            <option value="mlx_all">{t("models.mlxAll")}</option>
          </optgroup>
        </select>
      </label>
      <label>{t("models.port")}<input required type="number" name="port" min="1024" max="65535" placeholder="19090" defaultValue={mlx[0]?.port}
        onInput={e=>e.currentTarget.setCustomValidity([8000,8022,8014,50101,18008].includes(Number(e.currentTarget.value))?t("models.portError"):"")}/></label>
      {mlx.length>0?<div className="mlx-profile">
        <strong>{t("models.mlxTitle")}</strong>
        <ul>{mlx.map(m=><li key={m.alias}><code>{m.model}</code> · {m.alias}</li>)}</ul>
        <p>{t("models.mlxHelp")}</p>
      </div>:<>
        <label>{t("models.name")}<input required name="name" defaultValue={name} maxLength={60} pattern=".*\S.*"/></label>
        <label>{t("models.alias")}<input required name="alias" defaultValue={preset} pattern="[a-z][a-z0-9_]{0,15}" maxLength={16}/></label>
        <label>{t("models.model")}<input required name="model" defaultValue={model} maxLength={120} pattern="[a-zA-Z0-9_][a-zA-Z0-9_.\/:+\-]*"/></label>
        <label>{t("models.version")}<input required name="version" defaultValue="1" maxLength={40} pattern="[a-zA-Z0-9_.\-]+"/></label>
        <label>{t("models.token")}<input name="token_env" placeholder="OMNIOCR_OCR_KEY" pattern="OMNIOCR_OCR_[A-Z0-9_]{1,48}" autoComplete="off"/></label>
        <label>{t("models.prompt")}<input name="prompt" maxLength={1024} placeholder={t("models.promptHint")}/></label>
        <label>{t("trial.tokens")}<input type="number" name="max_tokens" min="64" max="16384" placeholder="4096"/></label>
        <label>{t("trial.timeout")}<input type="number" name="timeout_s" min="1" max="120" placeholder="90"/></label>
      </>}
      <button className="primary" type="submit">{t("models.download")}</button>
    </form>
    <p role="status">{ready&&t("models.downloaded")} {t("models.macInstall")}</p>
    <details>
      <summary>{t("models.manual")}</summary>
      <code>./导入OCR模型.command --workspace "./workspace" "$HOME/Downloads/ocr-models.json"</code>
      <p>{t("models.install")}</p>
      <code>omniocr models import ocr-models.json --var "./workspace"</code>
    </details>
  </details>;
}
