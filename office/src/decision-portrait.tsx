import { useId } from "react";
import type { Appearance } from "@moldy/room-client/appearance";

// A small stationery illustration. Keep the speaker recognizable without
// mounting another animated WebGL renderer while the office is still running.
export function DecisionPortrait({ look, ready }: { look?: Appearance; ready: boolean }) {
  const id = useId();
  const tint = look?.tint ?? "#5fd6b4";
  const top = look?.top ?? "sprout";
  const outline = "M12 61Q12 21 40 21T68 61Q68 73 56 73H24Q12 73 12 61Z";
  const shape = look?.shape;
  const scale = shape === "chubby" ? "1.08 .88" : shape === "tall" ? ".87 1.05" : shape === "mini" ? ".84 .84" : "1 1";
  return <svg viewBox="0 0 80 80" className="office-decision-portrait" aria-hidden="true">
    <defs>
      <radialGradient id={id} cx=".34" cy=".24" r=".8">
        <stop stopColor="white" stopOpacity=".73" />
        <stop offset=".75" stopColor="white" stopOpacity=".08" />
        <stop offset="1" stopColor="#493119" stopOpacity=".14" />
      </radialGradient>
    </defs>
    <ellipse cx="40" cy="73" rx="29" ry="4" fill="#3e2c18" opacity=".14" />
    <g transform={`translate(40 73) scale(${scale}) translate(-40 -73)`} stroke="#493729" strokeWidth="1.6">
      <g className="office-portrait-top">
        {top !== "none" && <path d="M40 26Q41 18 38 13" fill="none" stroke="#537130" strokeWidth="3" />}
        {top === "sprout" && <g stroke="#496533">
          <path d="M39 17Q25 18 22 6Q36 4 39 17Z" fill="#90bd52" />
          <path d="M39 17Q43 3 57 6Q54 19 39 17Z" fill="#abc958" />
        </g>}
        {top === "flower" && <><path d="M38 6C33 -2 26 5 31 10C22 14 31 22 36 16C40 25 47 18 44 13C53 9 44 2 38 6Z" fill="#fbaaa9" /><circle cx="38" cy="11" r="3.5" fill="#ffda71" /></>}
        {top === "antenna" && <circle cx="38" cy="11" r="5" fill="#fb927f" />}
      </g>
      <path fill={tint} d={outline} />
      <path d={outline} fill={"url(#" + id + ")"} />
      <path d="M23 36Q26 31 32 29" strokeWidth="3.2" stroke="white" strokeOpacity=".75" fill="none" strokeLinecap="round" />
      <g fill="#35271e" stroke="none">
        <ellipse cx="31" cy="47" rx="3.2" ry="3.6"/><ellipse cx="52" cy="47" rx="3.2" ry="3.6"/>
        <circle cx="30" cy="46" r="1" fill="white"/><circle cx="51" cy="46" r="1" fill="white"/>
        <ellipse cx="25" cy="53" rx="4" ry="2.2" fill="#f27b68" opacity=".54"/>
        <ellipse cx="58" cy="53" rx="4" ry="2.2" fill="#f27b68" opacity=".54"/>
      </g>
      {look?.face === "glasses" && <g fill="none">
        <circle cx="31" cy="47" r="7"/><circle cx="52" cy="47" r="7"/><path d="M38 46Q41 44 45 46"/>
      </g>}
      <path d={ready ? "M37 52Q41 58 46 52" : "M39 53Q41 55 44 53"} fill="none" strokeWidth="2.1" strokeLinecap="round"/>
      <circle cx="17" cy="62" r="7" fill={tint} />
      <circle cx="61" cy={ready ? 59 : 62} r="7" fill={tint}/>
    </g>
  </svg>;
}
