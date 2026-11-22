import { describe,expect,it } from 'vitest';
import { LogFollow } from './logFollow';
describe('analysis log following',()=>{
  it('follows appended records until the reader scrolls up, then resumes explicitly',()=>{
    const follow=new LogFollow();const view={scrollTop:0,scrollHeight:700,clientHeight:200};
    follow.appended(view);expect(view.scrollTop).toBe(500);
    view.scrollHeight=800;follow.appended(view);expect(view.scrollTop).toBe(600);
    view.scrollTop=100;expect(follow.scrolled(view)).toBe(false);
    view.scrollHeight=1000;follow.appended(view);expect(view.scrollTop).toBe(100);
    follow.latest(view);expect(view.scrollTop).toBe(800);expect(follow.following).toBe(true);
  });
  it('resumes when the reader scrolls back to the latest record naturally',()=>{
    const follow=new LogFollow();const view={scrollTop:20,scrollHeight:900,clientHeight:200};
    follow.scrolled(view);expect(follow.following).toBe(false);
    view.scrollTop=690;follow.scrolled(view);expect(follow.following).toBe(true);
    view.scrollHeight=1000;follow.appended(view);expect(view.scrollTop).toBe(800);
  });
});
