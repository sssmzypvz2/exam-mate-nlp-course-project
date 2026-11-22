import type { Syllabus } from './types';
import type { SourceType } from './types';

export interface PreviewDocument {
  id: string; filename: string; sourceType: SourceType; size: number; isActive: boolean;
  isSample: boolean; status: 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED';
  supersedesId?: string; previewUrl?: string;
}
export interface PreviewEvent {
  id: string; at: string; kind: 'COURSE' | 'MATERIAL' | 'ANALYSIS' | 'ANSWER' | 'CORRECTION' | 'REVOKE' | 'CONFLICT';
  title: string; detail: string; topicId?: string; before?: string; after?: string;
}
export interface PreviewTask {
  status: 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'CANCELLED'; stage: number; progress: number;
  message: string; startedAt: string;
}
export interface PreviewCourse {
  id: string; name: string; semester: string; archived: boolean; createdAt: string;
  syllabus: Syllabus; documents: PreviewDocument[]; history: PreviewEvent[]; task: PreviewTask | null;
}
