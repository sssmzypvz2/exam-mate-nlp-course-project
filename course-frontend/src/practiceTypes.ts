import { z } from 'zod';
import { sourceSchema } from './types';

export const practiceTierIdSchema=z.enum(['basic','advanced','expert']);
export const practiceModeSchema=z.enum(['PRACTICE','MOCK']);
export const practiceDifficultySchema=z.enum(['BASIC','STANDARD','CHALLENGE']);
export const practiceQuestionTypeSchema=z.enum(['SINGLE_CHOICE','SHORT_ANSWER','CALCULATION','PROOF']);
export const practiceBillingModeSchema=z.enum(['TRIAL','ALIPAY_SANDBOX','ALIPAY_PRODUCTION']);
export const practiceTierSchema=z.object({
  id:practiceTierIdSchema,name:z.string(),description:z.string(),model:z.string().nullable(),available:z.boolean(),
  reason:z.string().nullable().optional(),thinking:z.boolean(),review_enabled:z.boolean(),
  price_per_question_cents:z.number().int().nonnegative(),max_questions:z.number().int().positive(),
});
export const practiceTiersSchema=z.object({billing_mode:practiceBillingModeSchema,currency:z.literal('CNY'),tiers:z.array(practiceTierSchema)});
export const practiceCoverageSchema=z.object({
  chapter_count:z.number().int().nonnegative(),covered_chapter_count:z.number().int().nonnegative(),
  topic_count:z.number().int().nonnegative(),selected_topic_count:z.number().int().nonnegative(),
  uncovered_chapters:z.array(z.string()),
}).superRefine((coverage,context)=>{
  if(coverage.covered_chapter_count>coverage.chapter_count||coverage.selected_topic_count>coverage.topic_count)context.addIssue({code:'custom',message:'Inconsistent paper coverage plan counts'});
});
export const practiceQuoteSchema=z.object({quote_id:z.string(),expires_at:z.string(),price_cents:z.number().int().nonnegative(),payable_cents:z.number().int().nonnegative(),billing_mode:practiceBillingModeSchema,topic_count:z.number().int().nonnegative(),warnings:z.array(z.string()),coverage:practiceCoverageSchema.nullable().optional()});
export const practiceProgressEventSchema=z.object({stage:z.string(),message:z.string(),updated_at:z.string(),current:z.number().nullable().optional(),total:z.number().nullable().optional()});
export const practiceQualityCategorySchema=z.enum(['CONDITIONS','ANSWER','SOLUTION','SCOPE','FORMAT','DUPLICATE','UNVERIFIED']);
export const practiceQualitySelectionSchema=z.object({
  candidate_count:z.number().int().min(1).max(25),reviewed_count:z.number().int().nonnegative(),
  rejected_count:z.number().int().nonnegative(),selected_count:z.number().int().nonnegative(),weak_model_recommended:z.boolean(),
}).strict().superRefine((selection,context)=>{
  if(selection.reviewed_count>selection.candidate_count||selection.rejected_count>selection.reviewed_count)context.addIssue({code:'custom',message:'Inconsistent candidate selection counts'});
});
// This public summary must never accept a model review, recomputed answer or free-text reason.
export const practiceQualitySchema=z.object({
  round:z.number().int().nonnegative(),max_repair_rounds:z.number().int().nonnegative(),
  accepted_count:z.number().int().nonnegative(),total:z.number().int().positive(),
  issues:z.array(z.object({question_index:z.number().int().positive(),categories:z.array(practiceQualityCategorySchema).min(1)}).strict()),
  selection:practiceQualitySelectionSchema.optional(),delivery_status:z.enum(['COMPLETED','COMPLETED_WITH_WARNINGS']).nullable().optional(),
}).strict().superRefine((quality,context)=>{
  if(quality.round>quality.max_repair_rounds||quality.accepted_count>quality.total||quality.issues.length>quality.total||quality.issues.some(issue=>issue.question_index>quality.total)||(quality.selection&&quality.selection.selected_count>quality.total))context.addIssue({code:'custom',message:'Inconsistent public quality counts'});
  if(new Set(quality.issues.map(issue=>issue.question_index)).size!==quality.issues.length||quality.issues.some(issue=>new Set(issue.categories).size!==issue.categories.length))context.addIssue({code:'custom',message:'Duplicate public quality details'});
});
export const practiceProfileSchema=z.object({course_level:z.enum(['INTRODUCTORY','UNDERGRADUATE','ADVANCED']),exam_style:z.enum(['MIXED','CONCEPTUAL','CALCULATION','PROOF']),institution_context:z.string().max(120).nullable().optional(),instructor_requirements:z.string().max(1000).nullable().optional(),duration_minutes:z.number().int().min(15).max(240).nullable().optional()});
export const practiceReferenceSchema=z.object({id:z.string(),course_id:z.string(),filename:z.string(),kind:z.enum(['PAST_EXAM','REFERENCE']),status:z.enum(['QUEUED','RUNNING','SUCCEEDED','FAILED']),is_active:z.boolean(),progress:practiceProgressEventSchema.extend({events:z.array(practiceProgressEventSchema).default([])}).nullable(),error_code:z.string().nullable(),page_count:z.number().int().nonnegative(),created_at:z.string(),summary:z.string().nullable().optional(),warnings:z.array(z.string()).default([])});
export const practiceReferencesSchema=z.object({references:z.array(practiceReferenceSchema)});
export const practiceQuestionSchema=z.object({
  id:z.string(),type:practiceQuestionTypeSchema,stem:z.string(),options:z.array(z.object({key:z.string(),text:z.string()})).default([]),
  topic_ids:z.array(z.string()),sources:z.array(sourceSchema),scope_basis:z.enum(['CONFIRMED','RANGE_INFERRED']),answer:z.string().optional(),explanation:z.string().optional(),verification:z.record(z.string(),z.unknown()).optional(),conditions:z.array(z.string()).optional(),solution_steps:z.array(z.string()).optional(),
});
export const practicePaperSchema=z.object({
  id:z.string(),course_id:z.string(),title:z.string(),status:z.enum(['QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED']),
  tier_id:practiceTierIdSchema,model:z.string().nullable(),mode:practiceModeSchema,difficulty:practiceDifficultySchema,
  question_count:z.number().int().positive(),price_cents:z.number().int().nonnegative(),payable_cents:z.number().int().nonnegative(),billing_mode:practiceBillingModeSchema,created_at:z.string(),
  progress:practiceProgressEventSchema.extend({events:z.array(practiceProgressEventSchema).default([])}).nullable().optional(),error_code:z.string().nullable().optional(),
  quality:practiceQualitySchema.nullable().optional(),
  coverage:practiceCoverageSchema.nullable().optional(),
  answers_revealed:z.boolean(),questions:z.array(practiceQuestionSchema),submission:z.record(z.string(),z.unknown()).nullable().optional(),usage:z.record(z.string(),z.unknown()).nullable().optional(),
  profile:practiceProfileSchema.partial().optional(),reference_ids:z.array(z.string()).optional(),
}).superRefine((paper,context)=>{
  if(!paper.answers_revealed&&paper.questions.some(question=>question.answer!==undefined||question.explanation!==undefined||question.verification!==undefined||question.conditions!==undefined||question.solution_steps!==undefined))context.addIssue({code:'custom',message:'Unrevealed paper includes protected answers'});
  if(paper.quality&&paper.quality.total!==paper.question_count)context.addIssue({code:'custom',message:'Quality summary does not match this paper'});
});
export const practicePapersSchema=z.object({papers:z.array(practicePaperSchema)});
export const practiceStatusSchema=z.enum(['QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED']);
// The library deliberately receives metadata only, never a full paper or answers.
export const practiceLibraryItemSchema=z.object({
  id:z.string(),course_id:z.string(),course_name:z.string(),title:z.string(),status:practiceStatusSchema,
  tier_id:practiceTierIdSchema,model:z.string().nullable(),mode:practiceModeSchema,difficulty:practiceDifficultySchema,
  question_count:z.number().int().positive(),created_at:z.string(),answers_revealed:z.boolean(),
  progress:z.object({stage:z.string(),message:z.string(),updated_at:z.string()}).nullable().optional(),
  error_code:z.string().nullable().optional(),
}).strict();
export const practiceLibrarySchema=z.object({papers:z.array(practiceLibraryItemSchema),total:z.number().int().nonnegative(),offset:z.number().int().nonnegative(),limit:z.number().int().positive()});
export type PracticeLibraryItem=z.infer<typeof practiceLibraryItemSchema>;
export type PracticeLibrary=z.infer<typeof practiceLibrarySchema>;
export type PracticeStatus=z.infer<typeof practiceStatusSchema>;
export type PracticeTier=z.infer<typeof practiceTierSchema>;
export type PracticeBillingMode=z.infer<typeof practiceBillingModeSchema>;
export type PracticeQuestion=z.infer<typeof practiceQuestionSchema>;
export type PracticePaper=z.infer<typeof practicePaperSchema>;
export type PracticeQuote=z.infer<typeof practiceQuoteSchema>;
export type PracticeCoverage=z.infer<typeof practiceCoverageSchema>;
export type PracticeTierId=z.infer<typeof practiceTierIdSchema>;
export type PracticeQuestionType=z.infer<typeof practiceQuestionTypeSchema>;
export type PracticeProfile=z.infer<typeof practiceProfileSchema>;
export type PracticeReference=z.infer<typeof practiceReferenceSchema>;
export interface PracticeSelection {course_id:string;tier_id:PracticeTierId;mode:z.infer<typeof practiceModeSchema>;question_count:number;question_types:PracticeQuestionType[];difficulty:z.infer<typeof practiceDifficultySchema>;include_inferred:boolean;reference_ids?:string[];profile?:PracticeProfile}
