const BASE=process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
// The same server with the local vision model switched on, sharing the same storage: a
// handwritten or hard form is sent there to be read by OCR and the model together.
const MODEL_BASE=process.env.NEXT_PUBLIC_MODEL_API_URL ?? "http://localhost:8001";
// What went wrong, in the server's own words. FastAPI sends {"detail": "..."} or, for a
// coded refusal, {"detail": {"code", "message"}}; shown raw, a reviewer saw JSON.
async function problem(r:Response){const text=await r.text();try{const d=JSON.parse(text).detail;if(typeof d==="string")return d;if(d?.message)return d.message}catch{}return text||`Request failed (${r.status})`}
export const imageUrl=(path:string)=>`${BASE}${path}`;
export const regenerateUrl=(id:string)=>`${BASE}/api/v1/form-analyses/${id}/regenerate`;
// A blank form is kept exactly as uploaded for the template's master; a filled one has the
// answers read on it lifted off the page instead.
// `linked`: a photo of a form already learned from its PDF was filed under that form instead.
export async function deriveTemplate(id:string,blank=false,name=""){const q=new URLSearchParams();if(blank)q.set("blank","true");if(name.trim())q.set("template_name",name.trim());const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/derive-template${q.toString()?`?${q}`:""}`,{method:"POST"});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<{template_id:string;field_count:number;linked:boolean}>}
// Every learned form, for the templates page, and the blank pages each copy is refilled onto.
// `master_source` "image": learned from a photo, so it reads copies but does not print them.
export type LearnedTemplate={template_id:string;template_name:string;page_count:number;field_count:number;taught_count:number;from_blank:boolean;master_source:"pdf"|"image"|null;copies_read:number;learned_at:string|null};
// A copy refused because its form was learned from a photo: the form's blank PDF is needed first.
export class NeedsCleanBlank extends Error{constructor(message:string,public templateId:string){super(message)}}
// The form's blank PDF replaces a photo's master. Refused if it is a different form.
export type BlankReport={template_id:string;version:number;field_count:number;matched_page:number;printing_found:number;taught_carried:number;taught_not_carried:string[]};
export async function uploadBlank(templateId:string,file:File){const body=new FormData();body.append("file",file);const r=await fetch(`${BASE}/api/v1/templates/${templateId}/blank`,{method:"POST",body});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<BlankReport>}
export async function listTemplates(){const r=await fetch(`${BASE}/api/v1/templates`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return (await r.json()).templates as LearnedTemplate[]}
export const templateImageUrl=(id:string,page=0)=>`${BASE}/api/v1/templates/${id}/pages/${page}/image`;
export async function analyze(files:File|File[],withModel=false){const body=new FormData();const list=Array.isArray(files)?files:[files];
// One page per file when a form was photographed a page at a time; the single-file field
// stays for PDFs and for anything already calling this.
if(list.length===1)body.append("file",list[0]);else list.forEach(f=>body.append("files",f));const r=await fetch(`${withModel?MODEL_BASE:BASE}/api/v1/form-analyses`,{method:"POST",body});if(!r.ok)throw new Error(await problem(r));return r.json()}
export async function getAnalysis(id:string){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return r.json()}
export type SlotCorrection={page_index:number;label:string;bbox:{x:number;y:number;width:number;height:number};value?:string|null;analysis_id?:string|null};
// A reviewer's word on where an answer lives teaches the matched template: the slot is
// read there on every later copy of the form. Positions are page fractions.
export async function teachTemplate(templateId:string,corrections:SlotCorrection[]){const r=await fetch(`${BASE}/api/v1/templates/${templateId}/corrections`,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify(corrections)});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<{template_id:string;page_count:number;field_count:number}>}
// `by` is filed with the value it replaces; a patient's edit is not a review, so it stays flagged.
export async function correctAnalysis(id:string,field:string,value:string,by="reviewer",reviewed=true){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/fields/${field}`,{method:"PATCH",headers:{"content-type":"application/json"},body:JSON.stringify({value,reviewed,corrected_by:by})});if(!r.ok)throw new Error(await problem(r))}
export type StoredForm={analysis_id:string;source_type:string;field_count:number;review_count:number;matched_known_template:string|null;stored_at:string};
export async function listAnalyses(){const r=await fetch(`${BASE}/api/v1/form-analyses`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return (await r.json()).analyses as StoredForm[]}
export type Attestation={scope:string;signed_by:string;signed_at:string;covers:string;field_ids:string[];note:string|null;still_current:boolean;identity?:string};
export type SignOffStatus={attestations:Attestation[];signed:boolean;fields_needing_review:number};
export async function signOffStatus(id:string){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/sign-off`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<SignOffStatus>}
export async function signOff(id:string,signedBy:string,note?:string){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/sign-off`,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({signed_by:signedBy,note})});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<{attestation:Attestation;fields_covered:number;still_flagged:string[]}>}
export type HistoryEvent={at:string;kind:string;summary:string;field_id:string|null;label:string|null;was:unknown;now:unknown;by:string|null};
export type FormHistory={analysis_id:string;patient_key:string|null;source:string;durable_events:number;events:HistoryEvent[]};
export async function formHistory(id:string){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/history`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<FormHistory>}
export type PatientChange={key:string;was:unknown;now:unknown};
export type PatientForm={analysis_id:string;stored_at:string;field_count:number;signed_off:boolean;changed_since_previous:PatientChange[]};
// `standard`: one answer per standard question across all the patient's forms, with any other value read for it.
export type StandardRow={key:string;label:string;value:string;also:string[]};
export type PatientRecord={patient_key:string;name:string|null;date_of_birth:string|null;standard:StandardRow[];forms:PatientForm[]};
export async function patientHistory(key:string){const r=await fetch(`${BASE}/api/v1/patients/${encodeURIComponent(key)}/history`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<PatientRecord>}
// Everyone the store can name, for the clinic portal; forms with no name and birth date are only counted.
export type Patient={patient_key:string;name:string|null;date_of_birth:string|null;forms:number;last_seen:string};
export async function listPatients(){const r=await fetch(`${BASE}/api/v1/patients`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<{patients:Patient[];unidentified_forms:number}>}
// The patient sign-in: a lookup by name and date of birth, not proof of identity.
export async function findPatient(name:string,dateOfBirth:string,account=""){const q=new URLSearchParams({name,date_of_birth:dateOfBirth,account});const r=await fetch(`${BASE}/api/v1/patients/find?${q}`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return r.json() as Promise<PatientRecord>}
// `aligned`: for a photo, "yes" when it was lined up with the blank, "no" when it could not be.
export type Regenerated={blob:Blob;templateId:string|null;unplaced:string[];aligned:string|null};
// Fetched rather than linked, because what the server has to say about the copy travels in
// the headers: which template was used, and which values it had nowhere to put.
export async function regenerate(id:string){const r=await fetch(regenerateUrl(id));if(!r.ok){const text=await r.text();let d:any;try{d=JSON.parse(text).detail}catch{}if(d?.code==="NEEDS_CLEAN_BLANK")throw new NeedsCleanBlank(d.message,d.template_id);throw new Error(typeof d==="string"?d:d?.message||text||`Request failed (${r.status})`)}const unplaced=(r.headers.get("X-Unplaced-Fields")??"").split(",").map(s=>s.trim()).filter(Boolean);return {blob:await r.blob(),templateId:r.headers.get("X-Template-Id"),unplaced,aligned:r.headers.get("X-Aligned")} as Regenerated}
// A form's tick-box questions and the options its learned blank prints. Choosing one records the
// tick in that option's own box, so a regenerated copy draws the X there.
export type ChoiceQuestion={field_id:string;question:string;options:string[]};
export async function listChoices(id:string){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/choices`,{cache:"no-store"});if(!r.ok)throw new Error(await problem(r));return (await r.json()).choices as ChoiceQuestion[]}
export async function chooseOption(id:string,field:string,option:number,by="reviewer",reviewed=true){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/choices/${field}`,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({option,reviewed,chosen_by:by})});if(!r.ok)throw new Error(await problem(r))}
// Saves data as a .json file. The API is another origin, where a link's `download` is ignored, so
// the data is fetched first and handed to the browser from here (through a link on the page:
// some browsers will not download from one that is not).
export function saveJson(name:string,data:unknown){const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),10000)}
// Removing a test upload or a learned form. A stored form is moved aside on the server and the
// deletion is recorded; a learned form is removed, and later uploads no longer match it.
export async function deleteAnalysis(id:string){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}`,{method:"DELETE"});if(!r.ok)throw new Error(await problem(r))}
export async function deleteTemplate(id:string){const r=await fetch(`${BASE}/api/v1/templates/${id}`,{method:"DELETE"});if(!r.ok)throw new Error(await problem(r))}
// A form a patient uploaded from their portal is filed under them, whatever name the page shows.
export async function markSubmittedBy(id:string,name:string,dob:string,account=""){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/submitted-by`,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({name,dob,account})});if(!r.ok)throw new Error(await problem(r))}
// A reviewer's word that a flagged answer is right as read: the flag goes, the value stays.
export async function confirmField(id:string,field:string,by="reviewer"){const r=await fetch(`${BASE}/api/v1/form-analyses/${id}/fields/${field}/confirm`,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({confirmed_by:by})});if(!r.ok)throw new Error(await problem(r))}
