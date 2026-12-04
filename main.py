
from typing import Any
from client.llm_client import LLMClient
import asyncio
import click


class CLI:
     def __init__(self):
         pass
     
     def run_single(self):
         pass 

async def run(messages: dict[str, Any]):
   
            
            
@click.command()
@click.argument("prompt", required=False)
def main():
    
    messages = [
        {
            'role': 'user',
            'content': "whats up"
        }
    ]
    asyncio.run(run(messages))
    print("done")

main()