import { request } from './api';
import { practiceLibrarySchema,practicePaperSchema,practicePapersSchema,practiceQuoteSchema,practiceReferenceSchema,practiceReferencesSchema,practiceTiersSchema } from './practiceTypes';
import type { PracticeSelection,PracticeStatus } from './practiceTypes';

const json=(body:unknown):RequestInit=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
const paperPath=(id:string)=>`/api/practice/papers/${encodeURIComponent(id)}`;
export const practiceApi={
  tiers:(signal?:AbortSignal)=>request('/api/practice/tiers',practiceTiersSchema,{},signal),
  quote:(body:PracticeSelection,signal?:AbortSignal)=>request('/api/practice/quote',practiceQuoteSchema,json(body),signal),
  create:(course_id:string,quote_id:string,idempotency_key:string,signal?:AbortSignal)=>request('/api/practice/papers',practicePaperSchema,json({course_id,quote_id,idempotency_key}),signal),
  list:(courseId:string,signal?:AbortSignal)=>request(`/api/practice/papers?course_id=${encodeURIComponent(courseId)}`,practicePapersSchema,{},signal),
  library:(filters:{course_id?:string;q?:string;status?:PracticeStatus;offset?:number;limit?:number}={},signal?:AbortSignal)=>{
    const search=new URLSearchParams();
    for(const [name,value] of Object.entries(filters))if(value!==undefined&&value!=='')search.set(name,String(value));
    return request(`/api/practice/library?${search}`,practiceLibrarySchema,{},signal);
  },
  read:(id:string,signal?:AbortSignal)=>request(paperPath(id),practicePaperSchema,{},signal),
  submit:(id:string,answers:{question_id:string;answer:string}[],idempotency_key:string,signal?:AbortSignal)=>request(`${paperPath(id)}/submit`,practicePaperSchema,json({answers,idempotency_key}),signal),
  cancel:(id:string,idempotency_key:string,signal?:AbortSignal)=>request(`${paperPath(id)}/cancel`,practicePaperSchema,json({idempotency_key}),signal),
  references:(courseId:string,signal?:AbortSignal)=>request(`/api/practice/references?course_id=${encodeURIComponent(courseId)}`,practiceReferencesSchema,{},signal),
  reference:(id:string,signal?:AbortSignal)=>request(`/api/practice/references/${encodeURIComponent(id)}`,practiceReferenceSchema,{},signal),
  uploadReference:(course_id:string,file:File,kind:'PAST_EXAM'|'REFERENCE',signal?:AbortSignal)=>{
    const body=new FormData();body.append('course_id',course_id);body.append('file',file);body.append('kind',kind);
    return request('/api/practice/references',practiceReferenceSchema,{method:'POST',body},signal,120000);
  },
  archiveReference:(id:string,idempotency_key:string,signal?:AbortSignal)=>request(`/api/practice/references/${encodeURIComponent(id)}/archive`,practiceReferenceSchema,json({idempotency_key}),signal),
};
