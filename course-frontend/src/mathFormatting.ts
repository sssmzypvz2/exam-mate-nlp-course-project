const mathPattern=()=>/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(?<!\\)\$([^\n$]+?)(?<!\\)\$/g;

export function restoreKnownMathEscape(text:string){
  // A model's single JSON backslash decodes \times as TAB + "imes".
  // Call only after recognizing a math fragment; never guess other commands.
  return text.replace(/\times(?![A-Za-z])/g,'\\times');
}
export function restoreMathTextEscapes(text:string){
  return text.replace(mathPattern(),match=>restoreKnownMathEscape(match));
}
export function mathSegments(text:string){
  const segments:{text:string;math:boolean;display:boolean}[]=[];
  let last=0;for(const match of text.matchAll(mathPattern())){
    const index=match.index!;if(index>last)segments.push({text:text.slice(last,index),math:false,display:false});
    segments.push({text:match[1]||match[2]||match[3]||match[4],math:true,display:match[1]!==undefined||match[2]!==undefined});last=index+match[0].length;
  }
  if(last<text.length)segments.push({text:text.slice(last),math:false,display:false});return segments;
}
