import katex from 'katex';
import 'katex/dist/katex.min.css';
import { mathSegments,restoreKnownMathEscape } from '../mathFormatting';
export { mathSegments,restoreKnownMathEscape } from '../mathFormatting';
export function MathText({text}:{text:string}){
  return <div className="math-text whitespace-pre-wrap break-words text-sm leading-7">{mathSegments(text).map((part,index)=>part.math?<span key={index} className={part.display?'my-3 block overflow-x-auto':'inline'} dangerouslySetInnerHTML={{__html:katex.renderToString(restoreKnownMathEscape(part.text),{displayMode:part.display,throwOnError:false,trust:false,strict:'warn',maxExpand:500,maxSize:20,output:'htmlAndMathml'})}}/>:<span key={index}>{part.text}</span>)}</div>;
}
