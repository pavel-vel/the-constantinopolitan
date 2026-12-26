// Staging rehearsal. Classify the invitation, never the institution or an event date.
// Keep this independent of the DOM so collection can replay exactly the same rules.
export const filters = {all:'All',jobs:'Jobs',funding:'Funding',papers:'Calls for papers',courses:'Courses',other:'Other'};
export const labels = {jobs:'Job',funding:'Funding',papers:'Call for papers',courses:'Course',other:'Other opportunity',news:'News'};

export function route({title,summary='',category}) {
  const heading=title.toLowerCase().replace(/[-‐‑]/g,' ');
  const text=heading+' '+summary.toLowerCase().replace(/[-‐‑]/g,' ');
  const suggestion=(kind,review='')=>({kind,review});
  const news=reason=>suggestion('news',reason);
  // The legacy scraper inferred "lecture" from "lecturer". Prefer an explicit
  // vacancy heading over that label, but never a speaker bio or award result.
  const titleOnly=!summary.trim() || /^update shared by /i.test(summary);
  const positionHeading=/^(?:\d{4}(?:\/\d{2,4})? )?(?:(?:research|post\s?doctoral|teaching) (?:associates?|assistants?|researchers?)|(?:senior )?lecturer in)\b/.test(heading);
  const positionType=/\b(?:internships?|(?:research|teaching|faculty|associate|post\s?doctoral) positions?)\b/.test(heading);
  const papers=/\b(?:calls? for (?:papers|abstracts|proposals|contributions|chapters|sessions)|(?:seeks?|invites?|inviting|welcomes?|accepts?) (?:\w+ ){0,2}(?:papers|sessions|abstracts|manuscripts|proposals|contributions)|submit (?:a |your )?(?:paper|abstract|proposal|manuscripts?|session)|(?:abstracts|proposals|papers|manuscripts) (?:are )?due|(?:submissions (?:are )?open|invite submissions))\b/.test(text);
  const invitation=/\b(?:apply|applications?|hiring|recruit\w*|vacanc\w*|invites? (?:applications|proposals|abstracts))\b/.test(text);
  const applying=invitation || /\b(?:applicants?|openings?|seeks?|offers?|invites?)\b/.test(text);
  const job=/\b(?:positions?|(?:faculty|time|year|director) posts?|vacanc\w*|directors?|professors?|professorships?|lecturers?|faculty post|editorial assistant|research (?:associate|assistant)|internships?|specialists?|appointment|post\s?doctoral researcher)\b/.test(text);
  const course=/\b(?:(?:summer|winter|spring|autumn|training|language|field) (?:schools?|courses?|program(?:me)?s?|institutes?)|(?:online|intensive|short) (?:courses?|institutes?)|training programmes?|language classes)\b/.test(text);
  const funding=/\b(?:fellowships?|bursar(?:y|ies)|grants?|studentships?|scholarships?|stipends?|(?:doctoral|research|travel) funding|funded (?:doctoral|doctorate|phd)|offers? [£€$][\d,]+ for)\b/.test(text);
  const unpaid=/\b(?:unpaid|affiliate program|nominate themselves|join (?:its |the )?committee)\b/.test(text);
  const residency=/\b(?:residenc(?:y|ies)|scholar in residence|research stays?)\b/.test(text);
  const jobListing=/\b(?:(?:assistant|associate|full) professor|professorship|(?:phd|post\s?doctoral|faculty) position|lecturer in|lectureship|tenure track|(?:teaching|research) associate (?:in|at)|research associate(?=:)|(?:humanities|associate) professor(?=,)|research assistant in)\b/.test(heading);
  if (/\b(?:winners? of|recipients? of|has (?:received|won|been awarded)|announces? (?:the )?(?:winners?|recipients?)|applications (?:have )?closed)\b/.test(text) && !papers) return news();
  if (titleOnly && (positionHeading || positionType) &&
      !/\b(?:on the|to speak|reflects|discusses|talks?|lecture|seminar|appointed)\b/.test(heading))
    return suggestion('jobs','Check the role against the original notice');
  if (titleOnly && /\bsummer (?:skills |training )?(?:seminars?|workshops?)\b/.test(heading))
    return suggestion('news','Check whether this is an application-based course');
  // The actual role of the speaker, or a previous award, needn't be an open offer.
  if (!invitation && !papers && ['lecture','publication','podcast'].includes(category)) return news();
  if (funding && /\b(?:grant proposals|grants? for|funding for|scholarships? to attend|research grants?)\b/.test(heading) &&
      (papers || applying)) return suggestion('funding',papers ? 'Check the grant application' : '');
  if (papers || (category==='call' && /\b(?:abstracts?|submissions?|proposals?)\b/.test(text)))
    return suggestion('papers',/\b(?:conference proposals|seeks? sessions)\b/.test(text) ? 'Check the type of proposal' : '');
  if (/\b(?:call for (?:membership|nominations)|volunteer program(?:me)?)\b/.test(heading))
    return suggestion('other','Check the participation terms');
  if (unpaid && (applying || residency || /affiliate program/.test(text)))
    return suggestion('other','Check the role and any financial support');
  if (course && !/\b(?:directors?|instructors?|teach(?:ing)? staff|lecturers?)\b/.test(text) &&
      (applying || /summer school|summer course/.test(text))) {
    if (/\b(?:grants?|bursaries|scholarships?|funding) (?:for|to attend)\b/.test(text)) return suggestion('funding');
    return suggestion('courses',funding ? 'Course with financial support' : '');
  }
  if (jobListing || (job && applying)) return suggestion('jobs',funding ? 'Check employment terms' : '');
  if (titleOnly && /\b(?:travel|research|study|support|project) grants?\b/.test(heading))
    return suggestion('funding','Check the application details');
  if (funding && (applying || /fellowship|studentship|bursary/.test(heading)))
    return suggestion('funding',/\b(?:junior research|post\s?doctoral) fellowship/.test(text) ? 'Check whether this is an appointment' : '');
  if (category==='call') return suggestion('other','Check the invitation before categorising it');
  if (residency && (applying || titleOnly)) return suggestion('other','Check funding for the residency');
  // Unclear announcements remain in News with an editorial flag. Registration alone is News.
  return news(/\b(?:apply|applications?|vacancies|submissions?|research award|post\s?doctoral|professor(?=,)|prize (?:\d{4}|in))\b/.test(text)
    ? 'Check what readers are invited to do' : '');
}
