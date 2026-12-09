# Examples — LinkedIn Comment Drafter

## Example invocation without firsthand evidence

> User: "Comment on this: https://www.linkedin.com/posts/<author-handle>_activity-<id>"
>
> Post: ends with "Seen this in your market?"
>
> User supplies no Story Bank example or personal work details.
>
> Skill: [parses URL, fetches the post, detects the closing question, and drafts variants]
>
> Skill returns: T1 Missing-Piece as the primary pick, with T7 Ask-a-Sharper-Question as backup. It does not claim the user has seen the pattern firsthand. T2 is eligible only after the user supplies a relevant example or number.
