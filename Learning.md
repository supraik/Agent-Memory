-If two users share one database of documents, how would I make sure each sees only their own?

Solution: i will store 2 thing , first who can read the doc and the content of the document itself

-Where would I put that check: in the query, or in Python after fetching?

can create a 2 table , 

-table A permission having column 
document name ,allowed

-Table B ,col -> document name, content

Query can be written in such a way , whosoever trying to fetch bring the content they are allowed to read , then fileter what relevent chunks we can bring


-What's one thing that could go wrong with my approach?


