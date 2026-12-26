import os
import json
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, EmailStr
import mysql.connector
from pypdf import PdfReader
from google import genai
from dotenv import load_dotenv

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

load_dotenv()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
ai = genai.Client(api_key=GEMINI_API_KEY)
MODEL = "gemini-3.5-flash-lite"

def connect_db():
    return mysql.connector.connect(
        host="localhost",
        user="root",
        password="sql@7314",
        database="resume"
    )

def delete_old_data():
    db = connect_db()
    pen = db.cursor()
    pen.execute("DELETE FROM interviews WHERE created_at < NOW() - INTERVAL 10 DAY")
    pen.execute("DELETE FROM resumes WHERE uploaded_at < NOW() - INTERVAL 10 DAY")
    db.commit()
    pen.close()
    db.close()

class RegisterInput(BaseModel):
    full_name: str
    email: EmailStr
    password: str
    role: str = "student"

class LoginInput(BaseModel):
    email: EmailStr
    password: str

class StartInput(BaseModel):
    student_id: int
    resume_id: int
    difficulty_level: str = "Moderate"

class AnswerInput(BaseModel):
    interview_id: int
    question_number: int
    question_text: str
    student_answer: str

# ==========================================
# MODULE 1: SIGNUP & LOGIN (ONLY 2 ADMINS ALLOWED)
# ==========================================
ALLOWED_ADMINS = ["tanvi@gmail.com", "mayuri@gmail.com"]  # <-- Put your 2 exact emails here

@app.post("/register")
def register(data: RegisterInput):
    # Block anyone else from registering as Admin
    if data.role == "admin" and data.email.lower() not in ALLOWED_ADMINS:
        raise HTTPException(
            status_code=403,
            detail="Only authorized project owners can register as Admin. Please select Student."
        )

    db = connect_db()
    pen = db.cursor()
    sql = "INSERT INTO users (full_name, email, password, role) VALUES (%s, %s, %s, %s)"
    pen.execute(sql, (data.full_name, data.email, data.password, data.role))
    db.commit()
    pen.close()
    db.close()
    return {"message": "Registered successfully"}

@app.post("/login")
def login(data: LoginInput):
    delete_old_data()
    db = connect_db()
    pen = db.cursor(dictionary=True)
    sql = "SELECT * FROM users WHERE email=%s AND password=%s"
    pen.execute(sql, (data.email, data.password))
    user = pen.fetchone()
    pen.close()
    db.close()

    if not user:
        raise HTTPException(status_code=401, detail="Wrong email or password")

    return {
        "message": "Login successful",
        "user_id": user["user_id"],
        "full_name": user["full_name"],
        "role": user["role"]
    }

# ==========================================
# MODULE 2: UPLOAD RESUME & FILL 5 PROFILE ROWS
# ==========================================
os.makedirs("uploaded_resumes", exist_ok=True)

@app.post("/upload-resume")
async def upload_resume(student_id: int = Form(...), file: UploadFile = File(...)):
    file_path = f"uploaded_resumes/{file.filename}"
    with open(file_path, "wb") as f:
        f.write(await file.read())

    reader = PdfReader(file_path)
    pdf_text = ""
    for page in reader.pages:
        pdf_text += page.extract_text() + "\n"

    prompt = f"""
    Extract these 5 details from the resume text below. Keep each value concise (1 line, separated by ' · ').
    If a section is missing in the resume, write 'Not mentioned'.
    Resume text:
    {pdf_text}

    Reply ONLY in valid JSON with these exact keys:
    {{
        "education": "Education details here",
        "skills": "Skills listed here",
        "projects": "Projects listed here",
        "certifications": "Certifications listed here",
        "experience": "Experience or internships listed here"
    }}
    """
    ai_reply = ai.models.generate_content(model=MODEL, contents=prompt)
    clean_text = ai_reply.text.strip().replace("```json", "").replace("```", "").strip()
    profile = json.loads(clean_text)

    keypoints_text = (
        f"Education: {profile['education']}\n"
        f"Skills: {profile['skills']}\n"
        f"Projects: {profile['projects']}\n"
        f"Certifications: {profile['certifications']}\n"
        f"Experience: {profile['experience']}"
    )

    db = connect_db()
    pen = db.cursor()
    sql = "INSERT INTO resumes (student_id, file_name, file_path, ai_keypoints) VALUES (%s, %s, %s, %s)"
    pen.execute(sql, (student_id, file.filename, file_path, keypoints_text))
    db.commit()

    resume_id = pen.lastrowid
    pen.close()
    db.close()

    return {
        "message": "Resume scanned successfully",
        "resume_id": resume_id,
        "profile": profile
    }

# ==========================================
# MODULE 3: START INTERVIEW & SET DIFFICULTY
# ==========================================
@app.post("/start-interview")
def start_interview(data: StartInput):
    db = connect_db()
    pen = db.cursor(dictionary=True)

    pen.execute("SELECT ai_keypoints FROM resumes WHERE resume_id=%s", (data.resume_id,))
    resume = pen.fetchone()

    sql = "INSERT INTO interviews (student_id, resume_id, difficulty_level, max_questions, time_limit_seconds, status) VALUES (%s, %s, %s, 10, 900, 'in_progress')"
    pen.execute(sql, (data.student_id, data.resume_id, data.difficulty_level))
    db.commit()
    interview_id = pen.lastrowid

    prompt = f"""
    You are VIVA, a friendly interviewer. Difficulty: {data.difficulty_level}.
    Student Resume: {resume['ai_keypoints']}
    Ask Question 1 of 10: Greet them and ask them to introduce themselves and talk about one specific project or skill from their resume.
    Give ONLY the question text.
    """
    ai_reply = ai.models.generate_content(model=MODEL, contents=prompt)

    pen.close()
    db.close()

    return {
        "interview_id": interview_id,
        "question_number": 1,
        "question_text": ai_reply.text.strip()
    }

@app.post("/set-difficulty")
def set_difficulty(interview_id: int, difficulty_level: str):
    db = connect_db()
    pen = db.cursor()
    pen.execute("UPDATE interviews SET difficulty_level=%s WHERE interview_id=%s", (difficulty_level, interview_id))
    db.commit()
    pen.close()
    db.close()
    return {"message": f"Difficulty updated to {difficulty_level}"}

# ==========================================
# MODULE 3 & 4: CHECK ANSWER + NEXT RESUME QUESTION
# ==========================================
@app.post("/submit-answer")
def submit_answer(data: AnswerInput):
    db = connect_db()
    pen = db.cursor(dictionary=True)

    pen.execute("""
        SELECT r.ai_keypoints, i.difficulty_level 
        FROM interviews i JOIN resumes r ON i.resume_id = r.resume_id 
        WHERE i.interview_id = %s
    """, (data.interview_id,))
    info = pen.fetchone()

    pen.execute("SELECT question_text FROM interview_qa WHERE interview_id=%s", (data.interview_id,))
    old_questions = [row["question_text"] for row in pen.fetchall()]

    prompt = f"""
    Student Resume: {info['ai_keypoints']}
    Difficulty: {info['difficulty_level']}
    Old Questions Asked: {old_questions}
    Current Question ({data.question_number}/10): {data.question_text}
    Student's Answer: {data.student_answer}

    1. Give a score out of 10.
    2. Write 1 short sentence of feedback.
    3. If question_number < 10, write Question {data.question_number + 1} strictly based on a project, skill, or detail in the Student Resume (do not repeat Old Questions). If question_number == 10, write "DONE".

    Reply ONLY in JSON format like this:
    {{"score": 8.0, "note": "Good explanation of your project.", "next_question": "Next question here"}}
    """
    ai_reply = ai.models.generate_content(model=MODEL, contents=prompt)
    clean_text = ai_reply.text.strip().replace("```json", "").replace("```", "")
    result = json.loads(clean_text)

    sql = "INSERT INTO interview_qa (interview_id, question_number, question_text, student_answer, question_score, ai_note) VALUES (%s, %s, %s, %s, %s, %s)"
    pen.execute(sql, (data.interview_id, data.question_number, data.question_text, data.student_answer, result["score"], result["note"]))
    db.commit()

    if data.question_number >= 10:
        pen.execute("UPDATE interviews SET status='completed' WHERE interview_id=%s", (data.interview_id,))
        db.commit()
        pen.close()
        db.close()
        return {"status": "completed"}

    pen.close()
    db.close()

    return {
        "status": "in_progress",
        "next_question_number": data.question_number + 1,
        "next_question_text": result["next_question"]
    }

# ==========================================
# MODULE 5: FINAL DASHBOARD & REPORT (WITH REAL DATES)
# ==========================================
@app.get("/dashboard/{interview_id}")
def get_dashboard(interview_id: int):
    db = connect_db()
    pen = db.cursor(dictionary=True)

    pen.execute("SELECT * FROM interview_qa WHERE interview_id=%s ORDER BY question_number", (interview_id,))
    qa_list = pen.fetchall()

    total_score = sum(row["question_score"] for row in qa_list)

    prompt = f"""
    Answers & Scores: {qa_list}
    Total Score: {total_score} out of 100.

    Reply ONLY in JSON format with these exact keys:
    {{
        "correctness_score": 16.0,
        "technical_score": 16.0,
        "communication_score": 12.0,
        "grammar_score": 12.0,
        "clarity_score": 12.0,
        "response_time_score": 12.0,
        "ai_feedback": "Short summary of performance",
        "improvement_area": "One or two topics to improve"
    }}
    """
    ai_reply = ai.models.generate_content(model=MODEL, contents=prompt)
    clean_text = ai_reply.text.strip().replace("```json", "").replace("```", "")
    report = json.loads(clean_text)

    pen.execute("DELETE FROM interview_reports WHERE interview_id=%s", (interview_id,))
    sql = """
    INSERT INTO interview_reports 
    (interview_id, overall_score, correctness_score, technical_score, communication_score, grammar_score, clarity_score, response_time_score, ai_feedback, improvement_area)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """
    pen.execute(sql, (
        interview_id, total_score,
        report["correctness_score"], report["technical_score"],
        report["communication_score"], report["grammar_score"],
        report["clarity_score"], report["response_time_score"],
        report["ai_feedback"], report["improvement_area"]
    ))
    db.commit()

    pen.execute("SELECT student_id FROM interviews WHERE interview_id=%s", (interview_id,))
    student_row = pen.fetchone()

    pen.execute("""
        SELECT i.interview_id, i.difficulty_level, r.overall_score, DATE_FORMAT(i.created_at, '%d %b') AS held_date
        FROM interview_reports r
        JOIN interviews i ON r.interview_id = i.interview_id
        WHERE i.student_id = %s
        ORDER BY i.interview_id ASC
    """, (student_row["student_id"],))
    history_list = pen.fetchall()

    pen.close()
    db.close()

    return {
        "overall_score": total_score,
        "rubric_breakdown": report,
        "question_wise_marks": qa_list,
        "history": history_list
    }

# ==========================================
# ADMIN: VIEW ALL USERS & SCORES
# ==========================================
@app.get("/admin/overview")
def admin_overview():
    delete_old_data()
    db = connect_db()
    pen = db.cursor(dictionary=True)

    pen.execute("SELECT user_id, full_name, email, role FROM users")
    users = pen.fetchall()

    pen.execute("""
        SELECT u.full_name, i.difficulty_level, r.overall_score, r.improvement_area
        FROM interview_reports r
        JOIN interviews i ON r.interview_id = i.interview_id
        JOIN users u ON i.student_id = u.user_id
    """)
    reports = pen.fetchall()

    pen.close()
    db.close()

    return {"users": users, "reports": reports}
