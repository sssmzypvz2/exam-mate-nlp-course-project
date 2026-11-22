export interface ScrollViewport {scrollTop:number;scrollHeight:number;clientHeight:number}
export class LogFollow {
  following=true;
  scrolled(view:ScrollViewport) {this.following=view.scrollHeight-view.clientHeight-view.scrollTop<=32;return this.following;}
  appended(view:ScrollViewport) {if(this.following)view.scrollTop=Math.max(0,view.scrollHeight-view.clientHeight);}
  latest(view:ScrollViewport) {this.following=true;this.appended(view);}
}
