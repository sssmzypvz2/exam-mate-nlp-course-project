import { z } from 'zod';

export const statusSchema = z.enum(['UNKNOWN', 'UNCERTAIN', 'CONFIRMED', 'NOT_COVERED']);
export const scopeCoverageSchema=z.enum(['ALL','PARTIAL','NONE','UNSURE']);
export const scopeAnswerSchema=z.object({coverage:scopeCoverageSchema,cutoff_position:z.number().int().positive().optional(),exception_topic_ids:z.array(z.string()).optional(),note:z.string().optional()});
export const scopeTargetSchema=z.object({unit_id:z.string(),label:z.string(),summary:z.string(),document_id:z.string().nullable(),chapter:z.string(),member_count:z.number(),member_topic_ids:z.array(z.string()),locator_kind:z.enum(['page','slide']).nullable(),start:z.number().nullable(),end:z.number().nullable()});
export const scopeClaimSchema=z.object({id:z.string(),unit_id:z.string(),label:z.string(),coverage:scopeCoverageSchema,cutoff_position:z.number().nullable(),exception_topic_ids:z.array(z.string()),note:z.string(),status:z.enum(['ACTIVE','SUPERSEDED','REVOKED','STALE']),supersedes_id:z.string().nullable(),created_at:z.string()});
export const scopeClaimResultSchema=z.object({claim:scopeClaimSchema,idempotent_replay:z.boolean()});
export const sourceSchema = z.looseObject({
  filename: z.string().optional(), page: z.number().nullable().optional(),
  slide: z.number().nullable().optional(), quote: z.string().optional(),
  document_id: z.string().optional(), source_type: z.string().optional(),
  content_role: z.string().optional(), extraction_quality: z.number().optional(),
});
export const topicSchema = z.object({
  id: z.string(), name: z.string(), standard_name: z.string(),
  importance: z.number().min(0).max(1), confidence: z.number().min(0).max(1),
  status: statusSchema, teaching_depth: z.enum(['UNKNOWN', 'DETAILED', 'BRIEF', 'NOT_COVERED']),
  revision: z.number(), retry_after: z.string().nullable(), source: z.array(sourceSchema),
  has_conflict: z.boolean().default(false), uncertainty_reasons: z.array(z.string()).default([]),
  score_basis: z.record(z.string(), z.unknown()).default({}),
  active_confirmation_id: z.string().nullable().default(null), needs_materials: z.boolean().default(false),
  scope_assessment:z.object({claim_id:z.string(),unit_id:z.string(),label:z.string(),inferred_status:z.enum(['LIKELY_COVERED','LIKELY_NOT_COVERED']),confidence:z.number(),basis:z.literal('RANGE_CLAIM')}).nullable().optional(),
});
export const progressEventSchema = z.object({stage: z.string(), message: z.string(), current: z.number().nullable(), total: z.number().nullable(), unit: z.string().nullable(), updated_at: z.string()});
export const jobSchema = z.object({
  id: z.string(), document_id: z.string(), status: z.enum(['QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED']),
  attempts: z.number(), warnings: z.array(z.string()), error_code: z.string().nullable(),
  created_at: z.string(), updated_at: z.string(),
  progress: progressEventSchema.extend({events: z.array(progressEventSchema).default([])}).nullable().optional(),
});
export const syllabusSchema = z.object({
  course_id: z.string(), course: z.string(), revision: z.number(),
  material_completeness: z.enum(['UNKNOWN', 'PARTIAL', 'COMPLETE']),
  completion_status: z.enum(['COMPLETE', 'PARTIAL']),
  completion_basis: z.literal('IDENTIFIED_CANDIDATE_TOPICS'), exam_scope_status: z.literal('UNKNOWN'),
  chapters: z.array(z.object({
    name: z.string(), topics: z.array(topicSchema),
    coverage: z.object({candidate_count: z.number(), confirmed_count: z.number(),
      not_covered_count: z.number(), unknown_count: z.number(), uncertain_count: z.number(),
      resolved_ratio: z.number().nullable(), conflict_count: z.number().default(0)}),
  })),
  unresolved_topic_ids: z.array(z.string()),
  scope_progress: z.object({candidate_count:z.number(),resolved_count:z.number(),unresolved_count:z.number(),conflict_count:z.number(),resolved_ratio:z.number().nullable(),certainty_ratio:z.number().min(0).max(1).nullable().optional(),range_certainty_ratio:z.number().min(0).max(1).nullable().optional(),inferred_count:z.number().optional(),active_scope_count:z.number().optional(),answered_scope_count:z.number().optional()}).optional(),
  scope_claims:z.array(scopeClaimSchema).optional(),
  documents: z.array(z.object({document_id: z.string(), filename: z.string(), latest_job: jobSchema.nullable(),
    source_type: z.string().default('UNKNOWN'), revision: z.number().default(0)})),
});
export const options = ['详细讲过', '简单提过', '没有讲', '不确定'] as const;
export type AnswerOption = typeof options[number];
export interface TopicAnswer {topic_id:string;option:AnswerOption}
export interface QuestionDraft {questionId:string;answers:Record<string,AnswerOption>}
export type ScopeAnswer=z.infer<typeof scopeAnswerSchema>;
export type ScopeTarget=z.infer<typeof scopeTargetSchema>;
export type ScopeClaim=z.infer<typeof scopeClaimSchema>;
export interface ScopeDraft {questionId:string;answer:Omit<ScopeAnswer,'coverage'>}
export const questionSchema = z.object({
  id: z.string(), priority: z.number(),
  kind: z.string().default('ASK_TOPIC'), reason: z.string().default(''),
  selection_method: z.enum(['AI','RULE_FALLBACK','RULE']).optional(), expected_information_gain: z.number().nullable().optional(),
  payload: z.object({question: z.string(), options: z.tuple([
    z.literal('详细讲过'), z.literal('简单提过'), z.literal('没有讲'), z.literal('不确定')]),
    related_topics: z.array(z.string()).min(1).max(8), topic_summaries:z.array(z.object({id:z.string(),name:z.string(),chapter:z.string()})).default([]),scope_target:scopeTargetSchema.nullable().optional()}),
});
export const questionsSchema = z.object({
  course_id: z.string(), revision: z.number(), question: questionSchema.nullable(),
  reason: z.enum(['AWAITING_ANSWER', 'ANALYSIS_PENDING', 'ANALYSIS_REQUIRED', 'ANALYSIS_FAILED',
    'NO_TOPICS', 'COOLDOWN', 'ZERO_PRIORITY', 'CURRENT_TOPICS_RESOLVED',
    'SOURCE_CONTEXT', 'NEEDS_MATERIAL', 'QUESTION_BUDGET', 'PLANNING_REQUIRED','PAUSED','PLANNING','PLANNING_FAILED','SCOPE_OUTLINE_READY']),
  plan_action: z.string().default('WAIT'), plan_reason: z.string().default(''),
  session_paused:z.boolean().default(false),
  question_batch:z.object({batch_id:z.string(),position:z.number().int().min(1),total:z.number().int().min(1),remaining:z.number().int().min(0)}).nullable().optional(),
});
export const uploadSchema = z.object({course_id: z.string(), document_id: z.string(), filename: z.string(),
  duplicate: z.boolean(), analysis_state: z.string()});
export const analyzeSchema = z.object({course_id: z.string(), jobs: z.array(jobSchema)});
export const answerSchema = z.object({course_id: z.string(), revision: z.number(), question_id: z.string(),
  idempotent_replay: z.boolean(), topic: z.object({id: z.string(), status: statusSchema}).passthrough()});
export const correctionSchema = answerSchema.omit({question_id: true});
export const userSchema = z.object({id: z.string(), username: z.string(), display_name: z.string(), role: z.enum(['ADMIN', 'USER']), active: z.boolean(), must_change_password: z.boolean(), created_at: z.string().optional(), last_login_at: z.string().nullable().optional()});
export const sessionSchema = z.object({authenticated: z.boolean(), label: z.string().optional(), user: userSchema.nullable().default(null), registration_enabled: z.boolean().default(false), account_auth_enabled: z.boolean().default(true)});
export const courseSchema = z.object({id: z.string(), name: z.string(), archived: z.boolean().default(false), created_at: z.string().optional()});
export const coursesSchema = z.object({courses: z.array(courseSchema)});
export const historySchema = z.object({events: z.array(z.object({id: z.string(), at: z.string(), kind: z.string(), title: z.string(), detail: z.string(), topic_id: z.string().nullable().optional(), before: z.unknown().optional(), after: z.unknown().optional()})), total: z.number().optional(), offset: z.number().optional(), limit: z.number().optional()});
export const documentsSchema = z.object({documents: z.array(z.object({id: z.string(), document_id: z.string(), filename: z.string(), source_type: z.string(), is_active: z.boolean(), revision: z.number().default(0), created_at: z.string(), status: z.string(), latest_job: jobSchema.nullable(), file_url: z.string()}))});
export const adminUsersSchema = z.object({users: z.array(userSchema)});
export const adminStatsSchema = z.object({users: z.number(), active_users: z.number(), administrators: z.number(), courses: z.number(), documents: z.number(), jobs: z.record(z.string(), z.number())});
export const adminAuditSchema = z.object({events: z.array(z.object({id: z.string(), actor_id: z.string().nullable(), target_id: z.string().nullable(), action: z.string(), detail: z.record(z.string(), z.unknown()), created_at: z.string()}))});
export const documentUpdateSchema = z.object({document_id: z.string(), source_type: z.string(), is_active: z.boolean(), revision: z.number()});
export const sourceTypes = ['TEACHER_SLIDES', 'BOARD_PHOTO', 'PERSONAL_NOTES', 'TEXTBOOK', 'ASSIGNMENT', 'OTHER', 'UNKNOWN'] as const;
export type SourceType = typeof sourceTypes[number];
export const sourceLabels: Record<SourceType, string> = {TEACHER_SLIDES: '教师课件', BOARD_PHOTO: '课堂板书',
  PERSONAL_NOTES: '个人课堂笔记', TEXTBOOK: '教材 / 参考书', ASSIGNMENT: '作业', OTHER: '其他资料', UNKNOWN: '暂不清楚'};
export interface Correction {topic_id: string; expected_revision: number; action: 'SET' | 'REVOKE'; option?: Exclude<AnswerOption, '不确定'>; reason: string; idempotency_key: string}

export type Topic = z.infer<typeof topicSchema>;
export type Syllabus = z.infer<typeof syllabusSchema>;
export type Questions = z.infer<typeof questionsSchema>;
export type UploadResult = z.infer<typeof uploadSchema>;
export type User = z.infer<typeof userSchema>;
export type Session = z.infer<typeof sessionSchema>;
export type CourseSelection = z.infer<typeof courseSchema>;
export type CourseHistory = z.infer<typeof historySchema>;
export type CourseDocuments = z.infer<typeof documentsSchema>;
export type AnalysisJob = z.infer<typeof jobSchema>;
export interface Gateway {
  syllabus(courseId: string, signal?: AbortSignal): Promise<Syllabus>;
  questions(courseId: string, signal?: AbortSignal): Promise<Questions>;
  upload(file: File, courseId: string | null, courseName: string, sourceType: SourceType, supersedesId?: string): Promise<UploadResult>;
  analyze(courseId: string, completeness: 'PARTIAL' | 'COMPLETE', force?: boolean): Promise<unknown>;
  answer(courseId: string, questionId: string, option: AnswerOption, key: string, selectedTopicIds?:string[]): Promise<unknown>;
  answerTopics?(courseId:string,questionId:string,answers:TopicAnswer[],key:string):Promise<unknown>;
  answerScope?(courseId:string,questionId:string,answer:ScopeAnswer,key:string):Promise<unknown>;
  continueDetails?(courseId:string):Promise<Questions>;
  changeScopeClaim?(courseId:string,claimId:string,action:'correct'|'revoke',key:string,answer?:ScopeAnswer):Promise<unknown>;
  correct(courseId: string, correction: Correction): Promise<unknown>;
  updateDocument(courseId: string, documentId: string, revision: number, change: {source_type?: SourceType; is_active?: boolean}): Promise<unknown>;
  plan(courseId: string): Promise<Questions>;
  pause?(courseId:string):Promise<Questions>;
  resume?(courseId:string):Promise<Questions>;
}
